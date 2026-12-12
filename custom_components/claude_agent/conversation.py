"""Assist conversation agent backed by the Claude Agent tool loop."""

from __future__ import annotations

from typing import Literal

from homeassistant.components import conversation
from homeassistant.config_entries import ConfigEntry, ConfigSubentry
from homeassistant.const import MATCH_ALL
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN
from .runtime import ClaudeAgentRuntime


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """One conversation entity per conversation subentry."""
    runtime: ClaudeAgentRuntime = entry.runtime_data
    for sub in runtime.subentries_conversation:
        async_add_entities(
            [ClaudeConversationEntity(entry, sub)], config_subentry_id=sub.subentry_id
        )


class ClaudeConversationEntity(conversation.ConversationEntity):
    """Chat with the agent via Assist."""

    _attr_has_entity_name = True
    _attr_name = None
    _attr_supported_features = conversation.ConversationEntityFeature.CONTROL

    def __init__(self, entry: ConfigEntry, sub: ConfigSubentry) -> None:
        self.runtime: ClaudeAgentRuntime = entry.runtime_data
        self._sub = sub
        self._attr_unique_id = sub.subentry_id
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, sub.subentry_id)},
            name=sub.title,
            manufacturer="Anthropic",
            model="Claude Agent Assist",
            entry_type=DeviceEntryType.SERVICE,
            via_device_id=self.runtime.main_device_id,
        )

    @property
    def supported_languages(self) -> list[str] | Literal["*"]:
        return MATCH_ALL

    async def _async_handle_message(
        self,
        user_input: conversation.ConversationInput,
        chat_log: conversation.ChatLog,
    ) -> conversation.ConversationResult:
        text = await self.runtime.async_chat(
            self._sub, chat_log.conversation_id, user_input.text
        )
        chat_log.async_add_assistant_content_without_tools(
            conversation.AssistantContent(agent_id=user_input.agent_id, content=text)
        )
        return conversation.async_get_result_from_chat_log(user_input, chat_log)
