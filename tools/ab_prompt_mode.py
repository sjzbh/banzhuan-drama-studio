"""T1 A/B：同两镜，长提示词（full）和短提示词（lean）各跑一遍，再打分对比。

    python tools/ab_prompt_mode.py ep0002                 # dry-run：看要跑哪几镜、多少钱
    python tools/ab_prompt_mode.py ep0002 --yes           # 真跑
    python tools/ab_prompt_mode.py ep0002 s3 s16 --yes    # 指定镜头

流程：
  full 模式生成 → 打分 → lean 模式重新生成同样的镜头 → 打分 → 并排对比

为什么必须先有首帧：lean 靠首帧图锁空间，没有首帧的 A/B 对 lean 不公平。
工具会先检查，缺首帧直接拒绝执行。

跑完会恢复你原来的 prompt_mode，不会把设置留在 lean。
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from darkroom.bible import CharacterBibleService  # noqa: E402
from darkroom.config import Config  # noqa: E402
from darkroom.pipeline import EpisodeService, VIDEO_PRICE_PER_SECOND_YUAN  # noqa: E402
from darkroom.scoring import ShotScorer  # noqa: E402
from darkroom.store import Library  # noqa: E402
from darkroom.style_bible import StyleBibleService  # noqa: E402

DEFAULT_SCENES = ["s3", "s16"]


def _parse(argv: list[str]) -> tuple[dict[str, object], list[str]]:
    opts: dict[str, object] = {}
    positional: list[str] = []
    index = 0
    while index < len(argv):
        arg = argv[index]
        if arg in {"--yes", "--prepare", "--prepare-only", "--skip-first-frame-check"}:
            opts[arg] = True
            index += 1
        elif arg.startswith("--"):
            opts[arg] = argv[index + 1] if index + 1 < len(argv) else ""
            index += 2
        else:
            positional.append(arg)
            index += 1
    return opts, positional


def _vault() -> Path:
    value = os.environ.get("PROMPT_DARKROOM_VAULT")
    if value:
        return Path(value)
    return Path(os.environ.get("LOCALAPPDATA", "")) / "PromptDarkroom" / "vault"


def _poll(service: EpisodeService, episode_id: str, scene_ids: list[str], timeout: int) -> None:
    wanted = set(scene_ids)
    deadline = time.time() + max(60, timeout)
    while time.time() < deadline:
        data = service.poll_scenes(episode_id)
        scenes = [s for s in (data.get("scenes") or []) if s.get("id") in wanted]
        if scenes and all(s.get("status") in {"succeeded", "failed"} for s in scenes):
            return
        time.sleep(5)


def _prompt_lengths(service: EpisodeService, episode: dict, scene: dict) -> tuple[int, int]:
    names = [str(n) for n in scene.get("characters") or []]
    bindings = [f"图片{i} 是角色「{name}」的参考组" for i, name in enumerate(names, 1)]
    full = service._scene_prompt(episode, scene, bindings, lean=False)
    lean = service._scene_prompt(episode, scene, bindings, lean=True)
    return len(full), len(lean)


def _prepare_frames(
    service: EpisodeService,
    scorer: ShotScorer,
    episode_id: str,
    scene_ids: list[str],
    *,
    apply: bool,
) -> int:
    """补首帧：每镜生成 4 张候选，按身份分数（再叠色板）挑最好的一张设为首帧。"""
    from darkroom.styles import resolve_style

    if not apply:
        print("")
        print(f"--prepare 会给 {'、'.join(scene_ids)} 各生成 4 张关键帧，按身份分数选首帧；加 --yes 才执行。")
        return 0
    episode = service._load(episode_id)
    settings = episode.get("settings") if isinstance(episode.get("settings"), dict) else {}
    palette = list(resolve_style(str(settings.get("styleKey") or "")).get("palette") or [])
    references = scorer.references_for(episode)
    print("")
    for scene_id in scene_ids:
        try:
            service.generate_keyframes(episode_id, scene_ids=[scene_id], count=4)
        except Exception as exc:
            print(f"  {scene_id} 关键帧生成失败：{type(exc).__name__}: {str(exc)[:160]}")
            continue
        episode = service._load(episode_id)
        scene = next((s for s in episode.get("scenes") or [] if s.get("id") == scene_id), None)
        if not scene:
            continue
        scorer.refresh_index()  # 新生成的关键帧不在旧索引里
        names = [str(n) for n in scene.get("characters") or []]
        best = None
        for candidate in scene.get("keyframeCandidates") or []:
            image_id = str(candidate.get("imageId") or "")
            if not image_id:
                continue
            row = scorer.score_image(image_id, names, references, palette)
            identity = (row.get("identity") or {}).get("avg") or 0.0
            color = (row.get("palette") or {}).get("avg") or 0.0
            combined = identity * 0.7 + color * 0.3
            if best is None or combined > best[0]:
                best = (combined, image_id, identity, color)
        if not best:
            print(f"  {scene_id} 没有可用候选")
            continue
        service.set_keyframe(episode_id, scene_id, best[1], role="first")
        print(f"  {scene_id}: 选中 {best[1]}  identity={best[2]:.0f}  palette={best[3]:.0f}")
    return 0


def main() -> int:
    opts, positional = _parse([arg for arg in sys.argv[1:] if arg.strip()])
    episode_id = positional[0] if positional else "ep0002"
    requested = positional[1:] or None
    timeout = int(opts.get("--timeout") or 900)

    config = Config(vault_dir=_vault())
    library = Library(config)
    service = EpisodeService(
        config,
        library,
        bibles=CharacterBibleService(config, library),
        style_bible=StyleBibleService(config),
    )
    episode = service._load(episode_id)
    scenes = [s for s in (episode.get("scenes") or []) if not s.get("trashed")]
    scorer = ShotScorer(config)

    if requested:
        picked = [s for s in scenes if s.get("id") in set(requested)]
        missing = sorted(set(requested) - {str(s.get("id")) for s in picked})
        if missing:
            print(f"找不到镜头：{'、'.join(missing)}")
            return 2
    else:
        picked = [s for s in scenes if s.get("id") in DEFAULT_SCENES]
        if len(picked) < 2:
            picked = [s for s in scenes if s.get("characters")][:2]

    if not picked:
        print("没有可做 A/B 的镜头")
        return 2

    print(f"episode={episode_id}  镜头：{'、'.join(str(s.get('id')) for s in picked)}")
    no_frame = [str(s.get("id")) for s in picked if not s.get("firstFrameImageId")]
    total_seconds = sum(int(s.get("duration") or 5) for s in picked) * 2
    cost = round(total_seconds * VIDEO_PRICE_PER_SECOND_YUAN, 2)
    print(f"两轮合计 {total_seconds}s，预估 ¥{cost}")
    print("")
    print(f"{'shot':<6}{'sec':<5}{'full':<7}{'lean':<7}首帧")
    for scene in picked:
        full_len, lean_len = _prompt_lengths(service, episode, scene)
        frame = "有" if scene.get("firstFrameImageId") else "缺"
        print(
            "{:<6}{:<5}{:<7}{:<7}{}".format(
                str(scene.get("id")), str(scene.get("duration") or 5), f"{full_len}字", f"{lean_len}字", frame
            )
        )

    if no_frame and not opts.get("--skip-first-frame-check"):
        if not opts.get("--prepare"):
            print("")
            print(f"缺首帧：{'、'.join(no_frame)}")
            print("lean 靠首帧图锁空间，没有首帧的 A/B 对 lean 不公平。")
            print("补首帧：python tools\\ab_prompt_mode.py ep0002 --prepare --yes")
            print("（或加 --skip-first-frame-check 硬跑）")
            return 2
        code = _prepare_frames(
            service,
            scorer,
            episode_id,
            [str(s.get("id")) for s in picked if str(s.get("id")) in no_frame],
            apply=bool(opts.get("--yes")),
        )
        if code != 0:
            return code
        if not opts.get("--yes"):
            return 0
        if opts.get("--prepare-only"):
            print("\n首帧已准备好；--prepare-only 到此为止，确认首帧没问题再跑 A/B。")
            return 0
        episode = service._load(episode_id)
        picked = [
            s for s in (episode.get("scenes") or [])
            if str(s.get("id")) in {str(p.get("id")) for p in picked}
        ]
        still = [str(s.get("id")) for s in picked if not s.get("firstFrameImageId")]
        if still:
            print(f"仍缺首帧：{'、'.join(still)}")
            return 2


    api_key, source = config.api_key()
    if not api_key:
        print("")
        print("没有配置 Ark API Key，无法真跑。")
        return 2
    print(f"\n密钥来源：{source}")

    if not opts.get("--yes"):
        print("\n这是 dry-run：没有生成、没有花钱。要真跑，加 --yes。")
        return 0

    original_mode = str(config.load_settings().get("prompt_mode") or "full")
    results: dict[str, dict] = {}
    scene_ids = [str(s.get("id")) for s in picked]
    try:
        for mode in ("full", "lean"):
            config.save_settings({"prompt_mode": mode})
            print(f"\n== {mode} 模式生成 ==")
            for scene_id in scene_ids:
                try:
                    service.generate_scenes(episode_id, [scene_id], force=True)
                except Exception as exc:
                    print(f"  {scene_id} 提交失败：{type(exc).__name__}: {str(exc)[:160]}")
            _poll(service, episode_id, scene_ids, timeout)
            latest = service._load(episode_id)
            failed = [
                (str(s.get("id")), str(s.get("error") or ""))
                for s in latest.get("scenes") or []
                if str(s.get("id")) in scene_ids and s.get("status") != "succeeded"
            ]
            if failed:
                for scene_id, message in failed:
                    print(f"  {scene_id} 生成失败：{message[:220]}")
                print("这轮没有可比的成片，A/B 中止（分数不会拿关键帧凑数）。")
                return 3
            report = scorer.score_episode(episode_id, scene_ids)
            results[mode] = {str(row["sceneId"]): row for row in report["rows"]}
            for row in report["rows"]:
                identity = (row.get("identity") or {}).get("avg")
                print(
                    "  {:<6} identity={:<6} verdict={}".format(
                        str(row.get("sceneId")),
                        "-" if identity is None else f"{identity:.0f}",
                        row.get("verdict") or "",
                    )
                )
    finally:
        config.save_settings({"prompt_mode": original_mode})
        print(f"\n已恢复 prompt_mode={original_mode}")

    print("")
    print(f"{'shot':<6}{'full':<22}{'lean':<22}差")
    for scene_id in scene_ids:
        full = results.get("full", {}).get(scene_id) or {}
        lean = results.get("lean", {}).get(scene_id) or {}
        full_identity = (full.get("identity") or {}).get("avg")
        lean_identity = (lean.get("identity") or {}).get("avg")
        delta = (
            "-"
            if full_identity is None or lean_identity is None
            else f"{lean_identity - full_identity:+.0f}"
        )
        print(
            "{:<6}{:<22}{:<22}{}".format(
                scene_id,
                "-" if full_identity is None else f"{full_identity:.0f} ({full.get('verdict')})",
                "-" if lean_identity is None else f"{lean_identity:.0f} ({lean.get('verdict')})",
                delta,
            )
        )

    out = Path(config.vault_dir) / "scores" / f"ab_{episode_id}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(
        json.dumps({"episode": episode_id, "scenes": scene_ids, "results": results}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(f"\n对比报告 -> {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
