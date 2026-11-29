"""填完 key 先跑这个：确认鉴权通不通，不花生成费。"""
import sys, json
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from minimax_api import MiniMaxClient, load_env

env = load_env()
print("读取 manju/.env")
print("  MINIMAX_API_KEY :", "已填（长度 %d）" % len(env.get("MINIMAX_API_KEY", "") or "")
      if env.get("MINIMAX_API_KEY") else "空 ← 还没填")
print("  MINIMAX_GROUP_ID:", env.get("MINIMAX_GROUP_ID") or "(空，走 Bearer)")
print("  HOST            :", env.get("MINIMAX_API_HOST") or "(默认)")
print()

if not env.get("MINIMAX_API_KEY"):
    print("先打开 G:\\harness\\manju\\.env 把 MINIMAX_API_KEY 填上")
    sys.exit(1)

c = MiniMaxClient()
print("用一个假 task_id 发查询请求，看服务端怎么回：")
print("  - 401/403  -> key 有问题")
print("  - 400/参数/业务错误 -> key 通过，鉴权正常")
print()
d = c.query_task("probe-not-a-real-task")
print("\n返回内容：")
print(json.dumps(d, ensure_ascii=False, indent=2)[:2000] if d else "(空)")
