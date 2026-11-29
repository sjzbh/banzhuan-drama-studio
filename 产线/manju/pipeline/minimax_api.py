"""MiniMax H3 视频接口封装（按量付费，非订阅）。

设计原则：不确定的端点/参数不要写死——失败时把完整响应打出来，便于按实际返回调整。
"""
import os, json, time, requests
from pathlib import Path

MANJU = Path(__file__).resolve().parent.parent


def load_env(path=None):
    p = Path(path) if path else (MANJU / ".env")
    env = {}
    if not p.exists():
        return env
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        env[k.strip()] = v.strip().strip('"').strip("'")
    return env


class MiniMaxClient:
    def __init__(self, key=None, group_id=None, host=None, model=None):
        env = load_env()
        self.key = key or env.get("MINIMAX_API_KEY", "")
        self.group_id = group_id or env.get("MINIMAX_GROUP_ID", "")
        self.host = (host or env.get("MINIMAX_API_HOST") or "https://api.minimax.chat").rstrip("/")
        self.model = model or env.get("MINIMAX_VIDEO_MODEL") or "MiniMax-H3"
        if not self.key:
            raise RuntimeError("MINIMAX_API_KEY 为空，先填 manju/.env")

    def _headers(self):
        h = {"Authorization": f"Bearer {self.key}", "Content-Type": "application/json"}
        return h

    def _params(self, extra=None):
        p = dict(extra or {})
        if self.group_id:
            p["GroupId"] = self.group_id
        return p

    def _dump(self, tag, r):
        print(f"[{tag}] HTTP {r.status_code}")
        try:
            print(json.dumps(r.json(), ensure_ascii=False, indent=2)[:1500])
        except Exception:
            print(r.text[:1500])

    def submit_video(self, prompt, duration=4, resolution="768P", ratio="9:16", **kw):
        """提交 H3 视频任务（v2 端点，content 数组格式）。

        ratio 必填且不能是 adaptive：16:9 / 4:3 / 1:1 / 3:4 / 9:16 / 21:9
        """
        body = {"model": self.model,
                "content": [{"type": "text", "text": prompt}],
                "ratio": ratio, "duration": duration, "resolution": resolution}
        body.update(kw)
        url = f"{self.host}/v2/video_generation"
        r = requests.post(url, headers=self._headers(), json=body, timeout=60)
        if r.status_code != 200:
            self._dump("submit", r)
            raise RuntimeError(f"提交失败 HTTP {r.status_code}")
        d = r.json()
        tid = d.get("task_id") or (d.get("data") or {}).get("task_id")
        if not tid:
            self._dump("submit", r)
            raise RuntimeError("响应里没有 task_id")
        print(f"  task_id = {tid}")
        return tid

    def query_task(self, task_id):
        url = f"{self.host}/v1/query/video_generation"
        r = requests.get(url, headers=self._headers(),
                         params=self._params({"task_id": task_id}), timeout=60)
        if r.status_code != 200:
            self._dump("query", r)
            return None
        return r.json()

    def fetch_file(self, file_id):
        url = f"{self.host}/v1/files/retrieve"
        r = requests.get(url, headers=self._headers(),
                         params=self._params({"file_id": file_id}), timeout=60)
        if r.status_code != 200:
            self._dump("file", r)
            return None
        return r.json()

    def wait(self, task_id, timeout=2400, interval=10):
        t0 = time.time()
        while time.time() - t0 < timeout:
            d = self.query_task(task_id)
            if d is None:
                time.sleep(interval)
                continue
            st = (d.get("status") or d.get("task_status") or "")
            print(f"  [{time.time()-t0:.0f}s] status={st}", flush=True)
            if st.lower() in ("success", "succeeded", "finished"):
                return d
            if st.lower() in ("fail", "failed", "error"):
                print(json.dumps(d, ensure_ascii=False)[:1200])
                return d
            time.sleep(interval)
        print("  轮询超时")
        return None

    def download(self, url, out_path):
        r = requests.get(url, stream=True, timeout=300)
        r.raise_for_status()
        out_path = Path(out_path)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        with open(out_path, "wb") as f:
            for chunk in r.iter_content(1 << 20):
                f.write(chunk)
        print(f"  已保存 {out_path}  {out_path.stat().st_size/1e6:.2f}MB")
        return out_path
