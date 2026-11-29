"""镜头评分 CLI：把「像不像」变成数字。

    python tools/score_shots.py --setup              # 检查环境 / 下载人脸模型
    python tools/score_shots.py ep0002               # 给全片已生成的镜头打分
    python tools/score_shots.py ep0002 s3 s16        # 只打这几镜
    python tools/score_shots.py ep0002 --motion      # 额外量运动曲线（动作起点/可用占比）
    python tools/score_shots.py ep0002 --calibrate   # 只验模型：角色定妆图两两比

报告写到 <vault>/scores/<episode>.json。只读本地文件，不花钱。
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from darkroom.config import Config  # noqa: E402
from darkroom.scoring import ShotScorer  # noqa: E402


def _vault() -> Path:
    value = os.environ.get("PROMPT_DARKROOM_VAULT")
    if value:
        return Path(value)
    return Path(os.environ.get("LOCALAPPDATA", "")) / "PromptDarkroom" / "vault"


def _parse(argv: list[str]) -> tuple[dict[str, object], list[str]]:
    opts: dict[str, object] = {}
    positional: list[str] = []
    index = 0
    while index < len(argv):
        arg = argv[index]
        if arg in {"--setup", "--status", "--calibrate", "--motion"}:
            opts[arg] = True
            index += 1
        elif arg.startswith("--"):
            opts[arg] = argv[index + 1] if index + 1 < len(argv) else ""
            index += 2
        else:
            positional.append(arg)
            index += 1
    return opts, positional


def main() -> int:
    opts, positional = _parse([arg for arg in sys.argv[1:] if arg.strip()])
    episode_id = positional[0] if positional else "ep0002"
    scene_ids = positional[1:]

    config = Config(vault_dir=_vault())
    scorer = ShotScorer(config)

    if "--status" in opts or "--setup" in opts:
        status = scorer.status()
        print(json.dumps(status, ensure_ascii=False, indent=2))
        if "--setup" in opts:
            result = scorer.install_models()
            print(json.dumps({"models": result}, ensure_ascii=False, indent=2))
        if not status.get("faceApi"):
            print("缺 opencv：pip install opencv-python-headless==4.11.0.86")
        return 0

    if "--calibrate" in opts:
        return _calibrate(scorer, episode_id)

    if "--video" in opts:
        chars = [item.strip() for item in str(opts.get("--chars") or "").split(",") if item.strip()]
        return _score_clip(scorer, episode_id, str(opts["--video"]), chars)

    try:
        report = scorer.score_episode(episode_id, scene_ids or None, with_motion="--motion" in opts)
    except MemoryError as exc:
        print(f"[内存不足] {exc}")
        return 3
    except RuntimeError as exc:
        print(f"[环境未就绪] {exc}")
        return 3

    out_dir = Path(config.vault_dir) / "scores"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"{episode_id}.json"
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    summary = report["summary"]
    print(f"episode={report['episode']}  style={report['styleKey']}  memory={report['memory']}")
    print(
        "scored={scored}/{sceneCount}  ok={ok} warn={warn} fail={fail}  avg={avgOverall}".format(
            **summary
        )
    )
    print("")
    print(f"{'shot':<6}{'beat':<6}{'id':<7}{'worst':<7}{'pal':<7}{'overall':<9}verdict  motion")
    for row in report["rows"]:
        identity = row.get("identity") or {}
        palette = (row.get("palette") or {}).get("avg")
        motion = row.get("motion") or {}
        if motion.get("moving"):
            motion_text = f"onset {motion.get('onset')}s / 可用 {float(motion.get('usableRatio') or 0):.0%}"
        elif motion:
            motion_text = "静止"
        else:
            motion_text = "-"
        print(
            "{:<6}{:<6}{:<7}{:<7}{:<7}{:<9}{:<9}{}".format(
                str(row.get("sceneId") or ""),
                str(row.get("beatIndex") or ""),
                "-" if identity.get("avg") is None else f"{identity['avg']:.0f}",
                "-" if identity.get("worst") is None else f"{identity['worst']:.0f}",
                "-" if palette is None else f"{palette:.0f}",
                "-" if row.get("overall") is None else f"{row['overall']:.0f}",
                row.get("verdict") or "",
                motion_text,
            )
        )
    print("")
    print(f"report -> {out_path}")
    return 0


def _score_clip(scorer: ShotScorer, episode_id: str, video: str, names: list[str]) -> int:
    """给一条已生成的视频打分：和本片所有有定妆图的角色比一遍。"""
    episode = scorer.load_episode(episode_id)
    references = scorer.references_for(episode)
    targets = names or list(references)
    if not video:
        print("用法：python tools/score_shots.py ep0002 --video <视频路径> [--chars 星瑕,织雪]")
        return 2
    from darkroom.styles import resolve_style

    settings = episode.get("settings") if isinstance(episode.get("settings"), dict) else {}
    palette = list(resolve_style(str(settings.get("styleKey") or "")).get("palette") or [])
    scene = {"id": Path(video).stem, "characters": targets, "videoFile": video}
    row = scorer.score_scene(scene, references, palette)
    print(json.dumps(row, ensure_ascii=False, indent=2))
    return 0


def _calibrate(scorer: ShotScorer, episode_id: str) -> int:
    """角色定妆图两两比：这个数字决定了「多像才算像」。

    AI 写实人像的余弦分布和真人不一样（ep0002 三张定妆图两两就有 0.38–0.46），
    所以评分必须用排名/概率，不能用写死的绝对阈值。
    """
    episode = scorer.load_episode(episode_id)
    references = scorer.references_for(episode)
    names = list(references)
    if len(names) < 2:
        print("少于 2 个角色有定妆图，无法标定")
        return 1
    pairs = []
    for index, name_a in enumerate(names):
        for name_b in names[index + 1:]:
            sim = scorer._cosine(references[name_a], references[name_b])
            pairs.append({"a": name_a, "b": name_b, "cosine": round(sim, 3)})
    print("不同角色之间的余弦（越高越难区分；这就是绝对阈值的下限）")
    for row in pairs:
        print(f"  {row['a']} vs {row['b']}: {row['cosine']:.3f}")
    values = [row["cosine"] for row in pairs]
    print(f"  平均 {sum(values) / len(values):.3f}  最高 {max(values):.3f}  最低 {min(values):.3f}")
    print("")
    print("实测参考（同画风）：同一个人 0.40–0.50，不同人 0.10–0.30；")
    print("跨画风时所有人都会掉到 0.10 附近，那种情况下分数不能当漂移读。")
    print(f"可见角色：{'、'.join(names)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
