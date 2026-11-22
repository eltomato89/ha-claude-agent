"""Config flow for Claude Agent."""

from __future__ import annotations

from functools import partial
import logging
from typing import Any

import anthropic
import voluptuous as vol

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigEntryState,
    ConfigFlow,
    ConfigFlowResult,
    ConfigSubentryFlow,
    OptionsFlow,
    SubentryFlowResult,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.httpx_client import get_async_client
from homeassistant.helpers.selector import (
    BooleanSelector,
    EntitySelector,
    EntitySelectorConfig,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .const import (
    ALL_PERMISSIONS,
    CONF_API_KEY,
    CONF_BLOCKED_ENTITIES,
    CONF_CONTEXT_ENTITIES,
    CONF_DRY_RUN,
    CONF_EFFORT,
    CONF_EVCC_URL,
    CONF_MAX_TOKENS,
    CONF_MAX_TURNS,
    CONF_MCP_URL,
    CONF_MODEL,
    CONF_NAME,
    CONF_NOTIFY_TARGETS,
    CONF_PERMISSIONS,
    CONF_PROMPT,
    CONF_REFUSAL_FALLBACK,
    CONF_REPLACE_PLANS,
    CONF_TOOL_ALLOW,
    CONF_TOOL_DENY,
    DEFAULT_EFFORT,
    DEFAULT_MAX_TOKENS,
    DEFAULT_MAX_TURNS,
    DEFAULT_MODEL,
    DEFAULT_TOOL_DENY,
    DOMAIN,
    EFFORTS,
    MODELS,
    PERM_NOTIFY,
    PERM_READ,
    PERM_SCHEDULE,
    SUBENTRY_CONVERSATION,
    SUBENTRY_TASK,
)

_LOGGER = logging.getLogger(__name__)

MODEL_DEFAULT_OPTION = "default"


async def _validate_api_key(hass: HomeAssistant, api_key: str) -> None:
    client = await hass.async_add_executor_job(
        partial(anthropic.AsyncAnthropic, api_key=api_key, http_client=get_async_client(hass))
    )
    await client.models.list(timeout=10.0)


def _notify_options(hass: HomeAssistant) -> list[SelectOptionDict]:
    services = hass.services.async_services_for_domain("notify")
    names = sorted(n for n in services if n not in ("send_message", "persistent_notification"))
    # companion apps first
    names.sort(key=lambda n: not n.startswith("mobile_app_"))
    return [SelectOptionDict(value=n, label=f"notify.{n}") for n in names]


def _settings_schema(hass: HomeAssistant, current: dict[str, Any]) -> vol.Schema:
    return vol.Schema(
        {
            vol.Optional(CONF_MCP_URL, default=current.get(CONF_MCP_URL, "")): TextSelector(
                TextSelectorConfig(type=TextSelectorType.URL)
            ),
            vol.Optional(CONF_EVCC_URL, default=current.get(CONF_EVCC_URL, "")): TextSelector(
                TextSelectorConfig(type=TextSelectorType.URL)
            ),
            vol.Required(CONF_MODEL, default=current.get(CONF_MODEL, DEFAULT_MODEL)): SelectSelector(
                SelectSelectorConfig(options=MODELS, custom_value=True)
            ),
            vol.Required(CONF_EFFORT, default=current.get(CONF_EFFORT, DEFAULT_EFFORT)): SelectSelector(
                SelectSelectorConfig(options=EFFORTS, translation_key="effort")
            ),
            vol.Optional(
                CONF_NOTIFY_TARGETS, default=current.get(CONF_NOTIFY_TARGETS, [])
            ): SelectSelector(
                SelectSelectorConfig(
                    options=_notify_options(hass), multiple=True, custom_value=True
                )
            ),
            vol.Optional(
                CONF_BLOCKED_ENTITIES, default=current.get(CONF_BLOCKED_ENTITIES, [])
            ): EntitySelector(EntitySelectorConfig(multiple=True)),
            vol.Required(
                CONF_REFUSAL_FALLBACK, default=current.get(CONF_REFUSAL_FALLBACK, True)
            ): BooleanSelector(),
        }
    )


class ClaudeAgentConfigFlow(ConfigFlow, domain=DOMAIN):
    """Main config flow."""

    VERSION = 1

    def __init__(self) -> None:
        self._api_key: str | None = None

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """API key."""
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                await _validate_api_key(self.hass, user_input[CONF_API_KEY])
            except anthropic.AuthenticationError:
                errors["base"] = "invalid_auth"
            except anthropic.APIConnectionError:
                errors["base"] = "cannot_connect"
            except Exception:
                _LOGGER.exception("Unexpected error validating the API key")
                errors["base"] = "unknown"
            else:
                self._api_key = user_input[CONF_API_KEY]
                return await self.async_step_settings()
        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(
                {vol.Required(CONF_API_KEY): TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))}
            ),
            errors=errors,
        )

    async def async_step_settings(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """MCP, EVCC, model and notification settings."""
        if user_input is not None:
            return self.async_create_entry(
                title="Claude Agent",
                data={CONF_API_KEY: self._api_key},
                options=user_input,
            )
        return self.async_show_form(step_id="settings", data_schema=_settings_schema(self.hass, {}))

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        """Options flow."""
        return ClaudeAgentOptionsFlow()

    @classmethod
    @callback
    def async_get_supported_subentry_types(
        cls, config_entry: ConfigEntry
    ) -> dict[str, type[ConfigSubentryFlow]]:
        """Tasks and Assist conversation agents."""
        return {SUBENTRY_TASK: AgentSubentryFlow, SUBENTRY_CONVERSATION: AgentSubentryFlow}


class ClaudeAgentOptionsFlow(OptionsFlow):
    """Edit the main settings."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Show settings."""
        if user_input is not None:
            return self.async_create_entry(data=user_input)
        return self.async_show_form(
            step_id="init",
            data_schema=_settings_schema(self.hass, dict(self.config_entry.options)),
        )


class AgentSubentryFlow(ConfigSubentryFlow):
    """Create/edit a task or a conversation agent."""

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        """New subentry."""
        return await self._async_form(user_input, new=True)

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Edit subentry."""
        return await self._async_form(user_input, new=False)

    async def _async_form(self, user_input: dict[str, Any] | None, new: bool) -> SubentryFlowResult:
        if self._get_entry().state is not ConfigEntryState.LOADED:
            return self.async_abort(reason="entry_not_loaded")
        is_task = self._subentry_type == SUBENTRY_TASK

        if user_input is not None:
            if user_input.get(CONF_MODEL) == MODEL_DEFAULT_OPTION:
                user_input.pop(CONF_MODEL)
            if user_input.get(CONF_EFFORT) == MODEL_DEFAULT_OPTION:
                user_input.pop(CONF_EFFORT)
            for key in (CONF_MAX_TURNS, CONF_MAX_TOKENS):
                if key in user_input:
                    user_input[key] = int(user_input[key])
            if new:
                title = user_input.pop(CONF_NAME)
                return self.async_create_entry(title=title, data=user_input)
            return self.async_update_and_abort(
                self._get_entry(), self._get_reconfigure_subentry(), data=user_input
            )

        current: dict[str, Any] = {} if new else dict(self._get_reconfigure_subentry().data)
        default_perms = (
            [PERM_READ, PERM_SCHEDULE, PERM_NOTIFY] if is_task else [PERM_READ, PERM_NOTIFY]
        )
        schema: dict[Any, Any] = {}
        if new:
            schema[vol.Required(CONF_NAME)] = str
        schema[vol.Required(CONF_PROMPT, default=current.get(CONF_PROMPT, ""))] = TextSelector(
            TextSelectorConfig(multiline=True)
        )
        schema[
            vol.Required(CONF_PERMISSIONS, default=current.get(CONF_PERMISSIONS, default_perms))
        ] = SelectSelector(
            SelectSelectorConfig(
                options=ALL_PERMISSIONS,
                multiple=True,
                mode=SelectSelectorMode.LIST,
                translation_key="permissions",
            )
        )
        if is_task:
            schema[
                vol.Optional(CONF_CONTEXT_ENTITIES, default=current.get(CONF_CONTEXT_ENTITIES, []))
            ] = EntitySelector(EntitySelectorConfig(multiple=True))
        schema[
            vol.Required(CONF_MODEL, default=current.get(CONF_MODEL, MODEL_DEFAULT_OPTION))
        ] = SelectSelector(
            SelectSelectorConfig(options=[MODEL_DEFAULT_OPTION, *MODELS], custom_value=True)
        )
        schema[
            vol.Required(CONF_EFFORT, default=current.get(CONF_EFFORT, MODEL_DEFAULT_OPTION))
        ] = SelectSelector(
            SelectSelectorConfig(options=[MODEL_DEFAULT_OPTION, *EFFORTS], translation_key="effort")
        )
        schema[
            vol.Required(CONF_MAX_TURNS, default=current.get(CONF_MAX_TURNS, DEFAULT_MAX_TURNS))
        ] = NumberSelector(NumberSelectorConfig(min=1, max=100, mode=NumberSelectorMode.BOX))
        schema[
            vol.Required(CONF_MAX_TOKENS, default=current.get(CONF_MAX_TOKENS, DEFAULT_MAX_TOKENS))
        ] = NumberSelector(NumberSelectorConfig(min=1024, max=64000, step=1024, mode=NumberSelectorMode.BOX))
        if is_task:
            schema[vol.Required(CONF_DRY_RUN, default=current.get(CONF_DRY_RUN, False))] = BooleanSelector()
            schema[
                vol.Required(CONF_REPLACE_PLANS, default=current.get(CONF_REPLACE_PLANS, True))
            ] = BooleanSelector()
        schema[vol.Optional(CONF_TOOL_ALLOW, default=current.get(CONF_TOOL_ALLOW, []))] = TextSelector(
            TextSelectorConfig(multiple=True)
        )
        schema[
            vol.Optional(CONF_TOOL_DENY, default=current.get(CONF_TOOL_DENY, DEFAULT_TOOL_DENY))
        ] = TextSelector(TextSelectorConfig(multiple=True))

        return self.async_show_form(
            step_id="user" if new else "reconfigure", data_schema=vol.Schema(schema)
        )
