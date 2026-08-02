# Hermes Agent

[Hermes Agent](https://github.com/NousResearch/hermes-agent) 是 Nous Research 开源的自我进化型 AI Agent。它可以接入 OpenAI、Anthropic、DeepSeek 等大模型，运行在你自己机器上，数据完全归你掌控。

**核心能力：**

- **自我进化** — 越用越聪明，自动从对话中学习和改进
- **不绑定厂商** — 随意切换模型提供商，不会被任何一个锁定
- **数据主权** — 自部署，所有数据留在你自己的机器上
- **20+ 消息平台** — 支持 Telegram、Discord、Slack、WhatsApp、微信等
- **70+ 内置工具** — 浏览器自动化、文件操作、代码执行、搜索等
- **MIT 开源** — 完全免费

---

## 快速部署

前提：已安装 Docker 和 Docker Compose。

```bash
bash deploy_hermes.sh
```

脚本自动完成拉取镜像、创建容器、配置环境变量。部署完成后：

| 服务 | 地址 |
|------|------|
| API Server (OpenAI 兼容) | `http://localhost:8642/v1` |
| Web Dashboard | `http://localhost:9119` |

---

## API 快速上手

Hermes 提供 OpenAI 兼容 API，任何用过 OpenAI SDK 的人都能直接上手。

### 1. 基础问答

```bash
curl -s http://localhost:8642/v1/chat/completions \
  -H "Authorization: Bearer <API_KEY>" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "deepseek-chat",
    "messages": [{"role": "user", "content": "一句话介绍 Hermes Agent"}],
    "stream": true
  }'
```

### 2. 多轮对话（带 Session 记忆）

创建 Session，后续对话带上 `X-Hermes-Session-Id` 头即可自动记住上下文：

```bash
# 创建 Session
curl -s http://localhost:8642/api/sessions \
  -H "Authorization: Bearer <API_KEY>" \
  -H "Content-Type: application/json" \
  -d '{"profile": "default"}'

# 在 Session 中对话
curl -s http://localhost:8642/v1/chat/completions \
  -H "Authorization: Bearer <API_KEY>" \
  -H "X-Hermes-Session-Id: <SESSION_ID>" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "deepseek-chat",
    "messages": [{"role": "user", "content": "还记得我上次问的问题吗？"}],
    "stream": true
  }'
```

### 3. 多 Profile 隔离

Hermes 支持多 Profile，每个 Profile 拥有独立的记忆、会话和 API Key。在 `~/.hermes/profiles/<name>/.env` 中配置即可，无需重启。

```bash
# 访问 work profile
curl -s http://localhost:8642/p/work/v1/chat/completions \
  -H "Authorization: Bearer <WORK_PROFILE_API_KEY>" \
  -H "Content-Type: application/json" \
  -d '{"model": "deepseek-chat", "messages": [...], "stream": true}'
```

---

## CLI 聊天客户端

`hermes_chat.py` 是一个演示客户端，展示如何完整对接 Hermes API：

```bash
pip install requests
python hermes_chat.py
```

功能：

- 多 Profile 选择，API Key 自动缓存
- Session 列表浏览、新建、分支、重命名
- 流式对话，实时展示 AI 工具调用过程
- 对话耗时与 Token 用量统计
- 自动加载历史消息，无缝继续上次对话

内置命令：`/help` `/fork` `/rename` `/skills` `/clear`

---

## 项目文件

| 文件 | 说明 |
|------|------|
| `deploy_hermes.sh` | Docker 一键部署脚本 |
| `hermes_chat.py` | CLI 聊天客户端（API 对接示例） |
| `hermes_intro.html` | 产品介绍页，浏览器直接打开 |

| `howto/` | Docker 安装与 Hermes 使用指南 |

## 更多

- [Hermes Agent GitHub](https://github.com/NousResearch/hermes-agent)
- [官方文档](https://hermes-agent.nousresearch.com/docs)
