# Hermes Client 设计方案（基于 User ID 的会话隔离）

## 1. 背景与目标

- **已有资产**：Django 主业务系统，拥有成熟的用户、用户组管理体系。
- **核心诉求**：为 Django 主业务安全接入 Hermes Agent AI 能力，**保持主业务纯净性**，避免引入过多 AI 逻辑造成“污染”。
- **关键需求**：
    - 多租户隔离：不同用户组（如市场部、研发部）使用独立的 AI 配置（Profile）。
    - 用户级会话隔离：同一用户组内的不同用户，各自会话历史互不可见。
    - 提供与主业务风格统一的 Web 聊天界面。

## 2. 核心设计原则

- **解耦优先**：AI 功能作为独立服务，Django 仅通过轻量代理交互。
- **复用优先**：完全复用 Django 原生用户、用户组和权限系统。
- **最小存储**：会话历史由 Hermes 管理，Django 侧仅存储必要的 `(user_id, session_id)` 映射关系，用于权限校验。

## 3. 总体架构

### 组件职责

| 组件 | 职责 |
| :--- | :--- |
| **Django 主业务** | 用户认证、用户组管理、Profile 映射配置 |
| **Django 代理视图** | 身份验证、查询 Profile 映射、转发请求至 Hermes API、维护 `(user_id, session_id)` 映射表 |
| **Hermes Client 前端** | 提供聊天界面 UI，管理 `session_id` 的本地存储 |
| **Hermes Gateway** | 接收 API 请求，路由至对应 Profile，管理会话历史（`state.db`） |

### 调用流程
┌────────┐ ┌─────────────────┐ ┌───────────────┐ ┌───────────────┐
│ 前端 │ │ Django 代理层 │ │ Hermes │ │ Hermes │
│ (UI) │ │ (身份验证/映射) │ │ Gateway │ │ Profile │
└───┬────┘ └────────┬────────┘ └───────┬───────┘ └───────┬───────┘
│ │ │ │
│ 1. 用户发起聊天请求 │ │ │
│───────────────────>│ │ │
│ │ 2. 验证用户身份 │ │
│ │ (Django Session) │ │
│ │ │ │
│ │ 3. 查询用户组 → Profile │ │
│ │ 映射关系 │ │
│ │ │ │
│ │ 4. 构造请求 Headers │ │
│ │ (携带 Profile) │ │
│ │───────────────────────>│ │
│ │ │ 5. 路由至对应 Profile│
│ │ │────────────────────>│
│ │ │ │ 6. 处理消息
│ │ │ │ 管理会话 (state.db)
│ │ │<────────────────────│
│ │<───────────────────────│ │
│<───────────────────│ │ │
│ 7. 显示 AI 响应 │ │ │
└────┴──────────────────┴────────────────────────┴─────────────────────┘

text

## 4. 核心数据模型

### 4.1 用户组 → Profile 映射（组间隔离）

- **Django 用户组** ↔ **Hermes Profile**
- 不同用户组使用不同 Profile，实现 AI 能力（模型、记忆、技能）完全隔离。

**存储方式（二选一）**：

**方案A：数据库表（灵活，推荐）**
```python
# hermes_client/models.py
from django.db import models
from django.contrib.auth.models import Group

class ProfileMapping(models.Model):
    group = models.OneToOneField(Group, on_delete=models.CASCADE)
    hermes_profile_name = models.CharField(max_length=100, unique=True)
    is_active = models.BooleanField(default=True)

    def __str__(self):
        return f"{self.group.name} → {self.hermes_profile_name}"
方案B：配置文件（零数据库侵入）

python
# settings.py
HERMES_PROFILE_MAPPING = {
    "研发组": "profile-rd",
    "市场组": "profile-marketing",
}
4.2 用户与会话映射表（用户级会话隔离）

目的：维护 Django 用户与 Hermes 会话 ID 的归属关系，防止用户 A 访问用户 B 的会话。

python
# hermes_client/models.py
from django.db import models
from django.conf import settings

class UserSessionMap(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    session_id = models.CharField(max_length=100, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)
    last_active = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [
            models.Index(fields=['user', 'session_id']),
        ]
5. 用户级会话隔离方案（核心）

5.1 机制说明

Hermes 原生支持通过 HTTP Header X-Hermes-Session-Id 来续接会话（PR #4333）。但该机制本身不包含用户身份校验——即任何知道 session_id 的人都可以加载该会话。

解决方案：在 Django 代理层维护 (user_id, session_id) 映射表，作为访问控制的第一道关卡。

场景	行为
首次对话（新建会话）	前端请求不携带 session_id。Django 代理转发请求至 Hermes，从响应头中捕获 Hermes 返回的新 session_id，存入 UserSessionMap 表关联当前用户，并返回给前端存储。
续接对话（已有会话）	前端请求携带 session_id。Django 代理先校验该 session_id 是否属于当前用户（查 UserSessionMap 表）。校验通过后，携带 X-Hermes-Session-Id 头转发给 Hermes。
查看历史会话列表	Django 代理查询 UserSessionMap 表，获取当前用户的所有 session_id 列表，再向 Hermes 的会话列表 API 请求这些会话的详情。
5.2 为什么需要 Django 侧的映射表？

层面	机制	解决的问题
Hermes 数据库	sessions 表包含 user_id 字段，支持按用户过滤	数据隔离：存储层面确保数据归属
Django 代理层	(user_id, session_id) 映射表	身份认证与授权：API 调用场景下，补足 Hermes 无法感知 Django 用户身份的问题，防止越权访问
两者形成“双保险”，但并不强制同时使用。你可以根据信任模型选择侧重其中一种。

6. 组件实现

6.1 代理视图核心逻辑

python
# hermes_client/views.py
import requests
from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from .models import ProfileMapping, UserSessionMap

@login_required
def chat_proxy(request):
    user = request.user

    # 1. 获取用户组并映射到 Profile
    user_group = user.groups.first()
    if not user_group:
        return JsonResponse({"error": "未分配用户组"}, status=403)

    profile_name = settings.HERMES_PROFILE_MAPPING.get(user_group.name)
    if not profile_name:
        return JsonResponse({"error": "用户组未配置 Profile"}, status=403)

    # 2. 获取前端传来的 session_id（可能为空）
    session_id = request.headers.get('X-Session-Id')

    # 3. 如果有 session_id，校验归属权
    if session_id:
        if not UserSessionMap.objects.filter(user=user, session_id=session_id).exists():
            return JsonResponse({"error": "无权访问该会话"}, status=403)

    # 4. 构造 Hermes API 请求
    headers = {
        "Authorization": f"Bearer {settings.HERMES_API_KEY}",
        "X-Hermes-Profile": profile_name,
        "Content-Type": "application/json"
    }
    if session_id:
        headers["X-Hermes-Session-Id"] = session_id

    payload = {
        "model": "hermes-agent",
        "messages": [{"role": "user", "content": request.POST.get('message')}]
    }

    # 5. 转发请求
    response = requests.post(
        f"{settings.HERMES_GATEWAY_URL}/v1/chat/completions",
        headers=headers,
        json=payload
    )

    # 6. 如果是新会话，从响应头获取 session_id 并存储映射
    new_session_id = response.headers.get('X-Hermes-Session-Id')
    if new_session_id and not session_id:
        UserSessionMap.objects.create(user=user, session_id=new_session_id)

    # 7. 返回响应
    resp_data = response.json()
    resp_data['session_id'] = new_session_id or session_id
    return JsonResponse(resp_data)
6.2 会话列表视图

python
@login_required
def session_list(request):
    user = request.user

    # 1. 从映射表获取当前用户的所有 session_id
    user_sessions = UserSessionMap.objects.filter(user=user).values_list('session_id', flat=True)

    # 2. 向 Hermes 请求会话详情
    headers = {
        "Authorization": f"Bearer {settings.HERMES_API_KEY}",
        "X-Hermes-Profile": get_profile_for_user(user),
        "Content-Type": "application/json"
    }

    # 注意：Hermes 的会话列表 API 可能不支持按 session_id 列表过滤，
    # 此处分两步：先获取所有会话，再在 Django 侧过滤；或扩展 Hermes API。
    # 具体实现取决于 Hermes 版本，以下为示意。
    response = requests.get(
        f"{settings.HERMES_GATEWAY_URL}/api/sessions",
        headers=headers,
        params={"session_ids": ",".join(user_sessions)}  # 需确认 Hermes 是否支持
    )
    return JsonResponse(response.json(), safe=False)
7. 数据存储总结

数据类型	存储位置	是否需要新建
用户、用户组、权限	Django 现有数据库	否
组 → Profile 映射	Django 配置文件或新建表	方案A：是（一张表）
方案B：否
用户 → session_id 映射	Django 新建表 UserSessionMap	是（必需）
聊天会话历史	Hermes state.db	否
AI 记忆/技能/配置	Hermes Profile 目录	否
8. 前端交互流程

操作	前端行为	后端行为
新建话题	不传 X-Session-Id Header	Django 代理转发请求至 Hermes，获取新 session_id，存入映射表，返回给前端
续接话题	在请求 Header 中携带 X-Session-Id	Django 代理校验归属权，通过后透传给 Hermes
查看历史列表	调用 /api/sessions 代理接口	Django 代理查询映射表，获取当前用户的所有 session_id，再向 Hermes 请求详情
切换话题	前端切换本地存储的 session_id	后续请求自动携带新的 session_id
9. 方案优势

高内聚，低耦合：AI 功能独立，Django 主业务保持纯净。
权限天然打通：完全复用 Django 用户体系，无需维护两套系统。
隔离彻底：Profile 实现组间隔离，UserSessionMap 实现组内用户会话隔离。
安全可控：Django 侧维护 (user_id, session_id) 映射，作为访问控制的第一道关卡，防止越权访问。
最小存储：Django 侧仅存储必要的映射关系，会话历史由 Hermes 全权管理。