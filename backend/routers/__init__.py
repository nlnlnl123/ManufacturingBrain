"""backend.routers — 按业务域拆分的 API 路由模块

主应用在 backend/api.py 中 include 这些 router。

注意：为避免循环导入，本包不在 __init__ 中聚合导入各 router，
各 router 应在 api.py 末尾按需单独 import。
"""
