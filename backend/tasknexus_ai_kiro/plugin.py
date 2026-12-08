from plugin_system.base import TaskNexusPlugin

from .provider import SERVICE_NAME, KiroProvider

PLUGIN_ID = "ai_kiro"


class AiKiroPlugin(TaskNexusPlugin):
    plugin_id = PLUGIN_ID
    name = "AI Agent：Kiro CLI"
    version = "1.0.0"
    description = "为 AI 底座插件提供 Kiro CLI 适配：命令构造、stream-json（ACP 事件）解析与按会话 ID 原生续聊。"

    def get_services(self) -> dict:
        return {SERVICE_NAME: KiroProvider()}
