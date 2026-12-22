# -*- coding: utf-8 -*-
"""后台管理模块包（app/admin）。

集中放置后台相关代码：
  - routes.py        路由与简单登录逻辑（仅保护 /admin 自身）
  - templates/       登录页 / 后台页 HTML
  - static/          后台专用 css / js（由 main.py 挂载在 /admin/static）

数据库表 AdminUser / AdminSession 仍定义在全局 models.py（SQLAlchemy 建表惯例），
本包通过 `from models import ...` 复用，不改动建表链路。
"""
