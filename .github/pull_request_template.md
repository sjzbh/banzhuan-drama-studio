## 改了什么

## 怎么验证

- [ ] `python -m unittest discover -s tests -p "test_*.py"`
- [ ] `python tools/check_api_docs.py`
- [ ] `node --experimental-vm-modules tools/check_frontend_modules.mjs`

## 自检

- [ ] 没有提交 `patch_*.py`、媒体大文件、密钥或本机绝对路径
- [ ] 新路由/新模块放到了指定目录
