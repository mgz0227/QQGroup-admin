from __future__ import annotations

import asyncio
import base64
import copy
import json
import math
import re
import secrets
import sys
import time
from contextlib import suppress
from functools import wraps
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from typing import Any, ClassVar

import astrbot.api.message_components as Comp
from astrbot.api import AstrBotConfig
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Context, Star
from astrbot.core.star.filter.command import CommandFilter
from astrbot.core.star.register.star_handler import get_handler_or_create
from astrbot.core.star.star import star_map
from astrbot.core.star.star_handler import EventType

from .bilibili import (
    BilibiliAPIError,
    BilibiliConfigError,
    BilibiliQRLogin,
    fetch_live_statuses,
    fetch_space_dynamics,
    fetch_wbi_keys,
    live_transition,
    parse_bilibili_uids,
    parse_dynamic_items,
    poll_qr_login,
    start_qr_login,
)
from .bilibili_card import (
    BilibiliCoverUnavailable,
    build_bilibili_card,
    bilibili_media_url_candidates,
    render_bilibili_card,
)
from .commands import COMMANDS, DEFAULT_NAMES, CommandPreferences
from .image_ocr import (
    embedded_image_text,
    is_remote_gif_ref,
    normalize_vision_image_ref,
    ocr_image_url,
)
from .management import BLOCKLIST_KEY, GroupManagement
from .moderation import ModerationWindows, normalize_message, valid_state_dict
from .qq_api import (
    QQAPIError,
    QQGroupAPI,
    future_rfc3339,
    infer_group_file_type,
    parse_duration,
    parse_openids,
    parse_qq_number_text,
    parse_qq_numbers,
    select_group_strategy,
    whitelist_diff,
)
from .review import (
    BilibiliLookupError,
    bilibili_uid_exists,
    keyword_reply_for_message,
    matched_keyword,
    parse_keywords,
    parse_request_bilibili_uid,
    verification_text,
)
from .web import GroupAdminWeb

QQ_PLATFORM_TYPES = (
    filter.PlatformAdapterType.QQOFFICIAL
    | filter.PlatformAdapterType.QQOFFICIAL_WEBHOOK
)
QQ_PLATFORM_NAMES = {"qq_official", "qq_official_webhook"}
INTERACTION_INTENT = 1 << 26
# QQ official docs expose GROUP_MEMBER_ADD with this intent, while the
# qq-botpy version bundled by AstrBot 4.27.4 does not expose a flag/parser.
GROUP_MEMBER_INTENT = 1 << 24
BUTTON_TOKEN_TTL = 15 * 60
SETTINGS_MESSAGE_TTL = 45
VERIFICATION_TOKEN_TTL = 5 * 60
MESSAGE_SEQ_MAX = 2_000_000_000
JOIN_LIST_LIMIT = 5
RECENT_RECALL_LIMIT = 50
QQ_RECALL_SAFE_DELAY_SECONDS = 115
WELCOME_PENDING_TTL = 24 * 60 * 60
WELCOME_PENDING_LIMIT = 2_000
COMMAND_PANEL_REMARK = "astrbot_plugin_qqgroup_admin managed"
COMMAND_PANEL = {
    "items": [
        {
            "type": "command",
            "name": "/审核设置",
            "desc": "配置审核与消息审查",
            "only_admin": True,
        },
        {
            "type": "command",
            "name": "/申请列表",
            "desc": "查看待处理入群申请",
            "only_admin": True,
        },
        {
            "type": "command",
            "name": "/禁言状态",
            "desc": "查看成员与全员禁言",
            "only_admin": True,
        },
        {
            "type": "command",
            "name": "/机器人状态",
            "desc": "检查机器人群内权限",
            "only_admin": True,
        },
        {
            "type": "command",
            "name": "/上传群文件",
            "desc": "发送公开 URL 文件到当前群",
            "only_admin": True,
        },
    ],
    "remark": COMMAND_PANEL_REMARK,
}
GROUP_TEMPLATE_KEY = "qq_group"
WELCOME_RULES_KEY = "welcome_rules"
LEGACY_WELCOME_RULES_KEY = "group_welcome_rules"
WELCOME_RULE_LIMIT = 100
WELCOME_MESSAGE_LIMIT = 4000
GLOBAL_AI_ENABLED_KEY = "global_ai_review_enabled"
GLOBAL_AI_PROVIDER_KEY = "global_ai_review_provider_id"
GLOBAL_AI_FALLBACKS_KEY = "global_ai_review_fallback_provider_ids"
GLOBAL_AI_CONFIRM_PROVIDER_KEY = "global_ai_review_confirm_provider_id"
GLOBAL_AI_CONFIRM_FALLBACKS_KEY = "global_ai_review_confirm_fallback_provider_ids"
GLOBAL_AI_TIMEOUT_KEY = "global_ai_review_timeout_seconds"
GLOBAL_AI_IMAGES_KEY = "global_ai_review_images_enabled"
GLOBAL_AI_BLOCK_THRESHOLD_KEY = "global_ai_review_block_threshold"
GLOBAL_AI_ACTION_KEY = "global_ai_review_action"
GLOBAL_IMAGE_KEYWORDS_KEY = "global_image_reject_keywords"
GLOBAL_IMAGE_OCR_ENABLED_KEY = "global_image_ocr_enabled"
GLOBAL_IMAGE_OCR_PROVIDER_KEY = "global_image_ocr_provider_id"
GLOBAL_IMAGE_OCR_TIMEOUT_KEY = "global_image_ocr_timeout_seconds"
GLOBAL_IMAGE_OCR_MAX_IMAGES_KEY = "global_image_ocr_max_images"
GLOBAL_AI_MIGRATED_KEY = "global_ai_review_migrated"
GLOBAL_POLICIES_KEY = "global_policy_profiles"
MAX_AI_FALLBACK_PROVIDERS = 3
AI_REVIEW_TOTAL_TIMEOUT_SECONDS = 20
AI_REVIEW_DEFAULT_BLOCK_THRESHOLD = 95
AI_REVIEW_ACTIONS = {"recall", "record_only"}
IMAGE_OCR_DEFAULT_TIMEOUT_SECONDS = 4
IMAGE_OCR_DEFAULT_MAX_IMAGES = 1
# AI and OCR are platform-wide controls.  Group policy profiles keep their
# scope for keyword/media rules, but never override this tuple.
GLOBAL_AI_POLICY_KEYS = (
    GLOBAL_AI_ENABLED_KEY,
    GLOBAL_AI_PROVIDER_KEY,
    GLOBAL_AI_FALLBACKS_KEY,
    GLOBAL_AI_CONFIRM_PROVIDER_KEY,
    GLOBAL_AI_CONFIRM_FALLBACKS_KEY,
    GLOBAL_AI_TIMEOUT_KEY,
    GLOBAL_AI_IMAGES_KEY,
    GLOBAL_AI_BLOCK_THRESHOLD_KEY,
    GLOBAL_AI_ACTION_KEY,
    "global_ai_reject_reply",
    "global_ai_reject_at_member",
    GLOBAL_IMAGE_OCR_ENABLED_KEY,
    GLOBAL_IMAGE_OCR_PROVIDER_KEY,
    GLOBAL_IMAGE_OCR_TIMEOUT_KEY,
    GLOBAL_IMAGE_OCR_MAX_IMAGES_KEY,
)
CONDITION_LOGICS = {"all", "any"}
FALLBACK_ACTIONS = {"pending", "decline", "approve"}
GROUP_ADMIN_ROLES = {"admin", "owner"}
GROUP_PERMISSION_ERROR_CODES = {11282, 40011030}
SETTINGS_ACTIONS = {
    "bind",
    "home",
    "conditions",
    "keywords",
    "bilibili",
    "native",
    "uid",
    "conditional",
    "uid_on",
    "uid_off",
    "direct_on",
    "direct_off",
    "all",
    "any",
    "pending",
    "decline",
    "approve",
    "sync",
    "off",
    "moderation",
    "mod_on",
    "mod_off",
    "ai_on",
    "ai_off",
    "image_on",
    "image_off",
    "repeat_on",
    "repeat_off",
    "verify_on",
    "verify_off",
    "bili_dynamic_on",
    "bili_dynamic_off",
    "bili_live_on",
    "bili_live_off",
}
STATE_KEY = "qqgroup_admin_state_v1"
CONFIG_BACKUP_KEY = "qqgroup_admin_config_backup_v1"
# The plugin directory is replaced during an AstrBot update.  Keep a bounded
# copy of user-owned join settings in the durable plugin KV state so a missing
# config file can be restored on the next load.
CONFIG_BACKUP_GROUP_LIMIT = 1_000
CONFIG_BACKUP_PROFILE_LIMIT = 100
CONFIG_BACKUP_WELCOME_LIMIT = 100
CONFIG_BACKUP_KEYWORD_REPLY_LIMIT = 100
# Keep identity state bounded so a busy deployment cannot grow its KV payload
# or make every WebUI query increasingly expensive.
MAX_UID_BINDINGS = 20_000
MAX_SUSPICIOUS_MEMBERS = 10_000
VIOLATION_REVIEW_STATUSES = frozenset({"pending", "confirmed", "false_positive"})

GLOBAL_POLICY_DEFAULTS = {
    "global_ai_input_block_enabled": False,
    "global_ai_input_block_keywords": "",
    "settings_command_enabled": True,
    "settings_panel_auto_recall": True,
    "bot_message_recall_seconds": 0,
    "verification_message_recall_enabled": True,
    "verification_message_timeout_seconds": 120,
    "mute_success_message": "已设置禁言，至 {expire_at}。",
    "global_reject_keywords": "",
    "global_message_reject_keywords": "",
    "global_message_reject_reply": "消息命中全局禁止关键词，已撤回。",
    "global_message_reject_at_member": True,
    "global_member_blacklist": "",
    "global_member_whitelist": "",
    "global_blacklist_reply": "成员命中群聊黑名单，消息已撤回。",
    "global_blacklist_at_member": True,
    GLOBAL_AI_ENABLED_KEY: False,
    GLOBAL_AI_PROVIDER_KEY: "",
    GLOBAL_AI_FALLBACKS_KEY: [],
    GLOBAL_AI_CONFIRM_PROVIDER_KEY: "",
    GLOBAL_AI_CONFIRM_FALLBACKS_KEY: [],
    GLOBAL_AI_TIMEOUT_KEY: AI_REVIEW_TOTAL_TIMEOUT_SECONDS,
    GLOBAL_AI_IMAGES_KEY: False,
    GLOBAL_AI_BLOCK_THRESHOLD_KEY: AI_REVIEW_DEFAULT_BLOCK_THRESHOLD,
    GLOBAL_AI_ACTION_KEY: "record_only",
    "global_ai_reject_reply": "消息未通过 AI 内容审核，已撤回。",
    "global_ai_reject_at_member": True,
    GLOBAL_IMAGE_KEYWORDS_KEY: "",
    "global_image_reject_reply": "图片文字命中全局禁止关键词，已撤回。",
    "global_image_reject_at_member": True,
    GLOBAL_IMAGE_OCR_ENABLED_KEY: False,
    GLOBAL_IMAGE_OCR_PROVIDER_KEY: "",
    GLOBAL_IMAGE_OCR_TIMEOUT_KEY: IMAGE_OCR_DEFAULT_TIMEOUT_SECONDS,
    GLOBAL_IMAGE_OCR_MAX_IMAGES_KEY: IMAGE_OCR_DEFAULT_MAX_IMAGES,
    "global_image_spam_enabled": False,
    "global_image_spam_count": 5,
    "global_image_spam_window_seconds": 15,
    "global_image_spam_group_min_members": 2,
    "global_image_spam_recall_count": 5,
    "global_image_spam_reply": "检测到连续发送图片或表情，相关消息已撤回。",
    "global_image_spam_at_member": True,
    "global_repeat_review_enabled": False,
    "global_repeat_count": 4,
    "global_repeat_window_seconds": 30,
    "global_repeat_mute_min_seconds": 60,
    "global_repeat_mute_max_seconds": 600,
    "global_repeat_reply": "检测到集中复读，已随机禁言一名参与者。",
    "global_repeat_at_member": True,
    "global_rate_limit_enabled": False,
    "global_rate_limit_count": 8,
    "global_rate_limit_window_seconds": 10,
    "global_rate_limit_recall_count": 5,
    "global_rate_limit_reply": "消息发送过于频繁，相关消息已撤回。",
    "global_rate_limit_at_member": True,
    "keyword_reply_cooldown_seconds": 0,
    "keyword_reply_recall_seconds": 0,
}

# AI/OCR controls are stored once at the plugin top level.  Keep this list for
# profile writes so a scoped policy can never create a second, misleading copy.
GLOBAL_SCOPED_POLICY_KEYS = tuple(
    key for key in GLOBAL_POLICY_DEFAULTS if key not in GLOBAL_AI_POLICY_KEYS
)

# Keep top-level runtime controls alongside the list snapshots.  These values
# are user-owned too, but must never include bilibili_cookie or other secrets.
CONFIG_BACKUP_RUNTIME_DEFAULTS = {
    "uid_review_interval_seconds": 60,
    "bilibili_live_interval_seconds": 60,
    "bilibili_dynamic_interval_seconds": 180,
}
CONFIG_BACKUP_GLOBAL_KEYS = tuple(
    dict.fromkeys((*GLOBAL_POLICY_DEFAULTS, *CONFIG_BACKUP_RUNTIME_DEFAULTS))
)
CONFIG_BACKUP_GLOBAL_TEXT_LIMIT = 1_400_000
CONFIG_BACKUP_GLOBAL_REPLY_LIMIT = 4_000
CONFIG_BACKUP_GLOBAL_INT_MAX = 2_592_000

GLOBAL_MEDIA_POLICY_KEYS = (
    "global_image_spam_enabled",
    "global_image_spam_count",
    "global_image_spam_window_seconds",
    "global_image_spam_group_min_members",
    "global_image_spam_recall_count",
    "global_image_spam_reply",
    "global_image_spam_at_member",
    "global_repeat_review_enabled",
    "global_repeat_count",
    "global_repeat_window_seconds",
    "global_repeat_mute_min_seconds",
    "global_repeat_mute_max_seconds",
    "global_repeat_reply",
    "global_repeat_at_member",
)

# Older scoped profiles predate global AI/OCR settings.  Inherit only these
# non-media fields from the top-level configuration; media spam/repeat values
# still need the legacy per-group compatibility path below.
GLOBAL_INHERIT_POLICY_KEYS = (
    "global_ai_input_block_enabled",
    "global_ai_input_block_keywords",
    "global_reject_keywords",
    "global_message_reject_keywords",
    "global_message_reject_reply",
    "global_message_reject_at_member",
    "global_member_blacklist",
    "global_member_whitelist",
    "global_blacklist_reply",
    "global_blacklist_at_member",
    GLOBAL_AI_ENABLED_KEY,
    GLOBAL_AI_PROVIDER_KEY,
    GLOBAL_AI_FALLBACKS_KEY,
    GLOBAL_AI_CONFIRM_PROVIDER_KEY,
    GLOBAL_AI_CONFIRM_FALLBACKS_KEY,
    GLOBAL_AI_TIMEOUT_KEY,
    GLOBAL_AI_IMAGES_KEY,
    GLOBAL_AI_BLOCK_THRESHOLD_KEY,
    GLOBAL_AI_ACTION_KEY,
    "global_ai_reject_reply",
    "global_ai_reject_at_member",
    GLOBAL_IMAGE_KEYWORDS_KEY,
    "global_image_reject_reply",
    "global_image_reject_at_member",
    GLOBAL_IMAGE_OCR_ENABLED_KEY,
    GLOBAL_IMAGE_OCR_PROVIDER_KEY,
    GLOBAL_IMAGE_OCR_TIMEOUT_KEY,
    GLOBAL_IMAGE_OCR_MAX_IMAGES_KEY,
    "global_rate_limit_enabled",
    "global_rate_limit_count",
    "global_rate_limit_window_seconds",
    "global_rate_limit_recall_count",
    "global_rate_limit_reply",
    "global_rate_limit_at_member",
    "keyword_reply_cooldown_seconds",
    "keyword_reply_recall_seconds",
    "verification_message_recall_enabled",
    "verification_message_timeout_seconds",
    "bot_message_recall_seconds",
)
AI_REVIEW_MAX_IMAGES = 3


def normalize_provider_ids(
    value: Any, *, limit: int = MAX_AI_FALLBACK_PROVIDERS
) -> list[str]:
    """Normalize provider IDs from WebUI text/list values while preserving order."""
    values = value if isinstance(value, (list, tuple)) else re.split(
        r"[,，;；\r\n]+", str(value or "")
    )
    result: list[str] = []
    for item in values:
        provider_id = str(item or "").strip()
        if provider_id and provider_id not in result:
            result.append(provider_id)
        if len(result) >= limit:
            break
    return result


def parse_member_list(value: Any, *, max_items: int = 10_000) -> list[str]:
    """Normalize member/union OpenIDs and optional bound Bilibili UIDs."""
    items = [
        item.strip()
        for item in re.split(r"[\s,，;；]+", str(value or ""))
        if item.strip()
    ]
    items = list(dict.fromkeys(items))
    if len(items) > max_items:
        raise ValueError(f"成员名单最多 {max_items} 个")
    if any(len(item) > 128 for item in items):
        raise ValueError("成员 OpenID 最多 128 个字符")
    return items


def normalize_welcome_rules(value: Any) -> list[dict[str, Any]]:
    """Normalize global welcome rules without making malformed config fatal."""
    # AstrBot serializes a template_list with one item as a mapping on some
    # versions.  Treat that shape as a one-item list instead of dropping the
    # configured welcome rule during plugin startup.
    if isinstance(value, dict):
        value = [value]
    elif not isinstance(value, (list, tuple)):
        return []
    result: list[dict[str, Any]] = []
    for index, raw in enumerate(list(value)[:WELCOME_RULE_LIMIT], 1):
        if not isinstance(raw, dict):
            continue
        message = str(
            raw.get("message") or raw.get("content") or raw.get("text") or ""
        ).strip()
        if not message:
            continue
        message = message[:WELCOME_MESSAGE_LIMIT]
        groups_value = raw.get("group_openids", raw.get("groups", []))
        if isinstance(groups_value, (list, tuple, set)):
            groups = [str(item).strip() for item in groups_value]
        else:
            groups = re.split(r"[\s,，;；]+", str(groups_value or ""))
        groups = list(dict.fromkeys(item for item in groups if item))
        groups = [item[:128] for item in groups[:10_000] if not any(ch.isspace() for ch in item)]
        try:
            recall = int(raw.get("auto_recall_seconds", raw.get("recall_seconds", 0)) or 0)
        except (TypeError, ValueError):
            recall = 0
        recall = min(120, max(0, recall))
        name = str(raw.get("name") or f"欢迎规则 {index}").strip()[:80]
        result.append(
            {
                "__template_key": "welcome_rule",
                "name": name or f"欢迎规则 {index}",
                "message": message,
                "group_openids": groups,
                "enabled": raw.get("enabled", True) is not False,
                "at_member": bool(raw.get("at_member", "{at_user}" in message)),
                "auto_recall_seconds": recall,
            }
        )
    return result


def guarded(handler):
    @wraps(handler)
    async def wrapper(*args, **kwargs):
        event = args[1]
        try:
            async for result in handler(*args, **kwargs):
                yield result
        except (QQAPIError, TypeError, ValueError, RuntimeError) as exc:
            yield event.plain_result(f"操作失败：{exc}")

    return wrapper


def split_message(text: str, limit: int = 3000) -> list[str]:
    chunks = []
    while len(text) > limit:
        split_at = text.rfind("\n", 0, limit + 1)
        if split_at <= 0:
            split_at = limit
        chunks.append(text[:split_at])
        text = text[split_at:].lstrip("\n")
    if text:
        chunks.append(text)
    return chunks or [""]


class QQCommandFilter(CommandFilter):
    """Expose one native command while accepting QQ's optional slash and inline @."""

    def __init__(self, key, handler_md):
        aliases = {name for name, action in DEFAULT_NAMES.items() if action == key}
        aliases.discard(COMMANDS[key].name)
        super().__init__(COMMANDS[key].name, aliases, handler_md)
        self.key = key

    def filter(self, event: AstrMessageEvent, cfg: AstrBotConfig) -> bool:
        # All command filters see the same event. Resolve even a miss only once.
        if not hasattr(event, "_qqgroup_admin_match"):
            plugin = getattr(star_map.get(__name__), "star_cls", None)
            if plugin is None or not plugin._command_group(event):
                event._qqgroup_admin_match = None
                return False
            event._qqgroup_admin_match = plugin.commands.current.match(
                event.get_message_str() or ""
            )
        match = event._qqgroup_admin_match
        return bool(match and match[0] == self.key and self.custom_filter_ok(event, cfg))


class QQGroupAdmin(Star):
    native_commands: ClassVar[dict[str, QQCommandFilter]] = {}

    def __init__(self, context: Context, config: AstrBotConfig) -> None:
        super().__init__(context)
        self.config = config
        self._review_task: asyncio.Task[None] | None = None
        self._recall_tasks: set[asyncio.Task[None]] = set()
        self._approval_lock = asyncio.Lock()
        self._last_approval_at = 0.0
        self._recall_lock = asyncio.Lock()
        self._last_recall_at = 0.0
        self._command_panel_lock = asyncio.Lock()
        self._approval_tokens: dict[str, tuple[float, str, str, str]] = {}
        self._approval_contexts: dict[str, dict[str, Any]] = {}
        self._settings_tokens: dict[str, tuple[float, str, str, str]] = {}
        self._verification_tokens: dict[str, tuple[Any, ...]] = {}
        self._verification_recall_tasks: dict[str, asyncio.Task[None]] = {}
        # Serialize challenge creation so a join-poll event and the first
        # blocked message cannot publish two prompts for the same member.
        self._verification_send_lock = asyncio.Lock()
        # QQ may deduplicate active messages that reuse botpy's default seq=1.
        self._outbound_message_seq = int(time.time_ns() % MESSAGE_SEQ_MAX) or 1
        self._keyword_reply_ready_at: dict[str, float] = {}
        self._bilibili_logins: dict[str, BilibiliQRLogin] = {}
        self._poll_cursors: dict[tuple[str, str], str] = {}
        self._welcome_poll_cursors: dict[tuple[str, str], str] = {}
        self._permission_diagnostics: dict[tuple[str, str], str] = {}
        self._patched_clients: dict[Any, Any] = {}
        self._patched_member_clients: dict[Any, Any] = {}
        self._patched_connect_clients: dict[Any, Any] = {}
        self._patched_connection_connects: dict[Any, Any] = {}
        self._patched_platform_senders: dict[Any, Any] = {}
        self._welcome_sent_at: dict[tuple[str, str, int], float] = {}
        self._welcome_pending: dict[tuple[str, str], tuple[float, dict[str, Any]]] = {}
        self._welcome_inflight: set[tuple[str, str]] = set()
        self._welcome_poll_warning_at: dict[tuple[str, str], float] = {}
        self._bilibili_retry_at = 0.0
        self._bilibili_live_retry_at = 0.0
        self._bilibili_dynamic_retry_at: dict[str, float] = {}
        self._bilibili_push_warning_at = 0.0
        self._bilibili_task: asyncio.Task[None] | None = None
        self._state_lock = asyncio.Lock()
        self._uid_bindings: dict[str, dict[str, Any]] = {}
        self._uid_binding_members: dict[tuple[str, str], str] = {}
        self._uid_binding_index_source = self._uid_bindings
        self._uid_binding_index_count = 0
        self._uid_binding_index_size = 0
        self._suspicious_members: dict[str, dict[str, Any]] = {}
        self._violation_records: list[dict[str, Any]] = []
        self._last_violation_state_save_at = 0.0
        self._violation_state_dirty = False
        self._violation_flush_task: asyncio.Task[None] | None = None
        self._bilibili_state: dict[str, dict[str, Any]] = {
            "live": {},
            "dynamic": {},
        }
        raw_group_config = self.config.get("auto_review_groups")
        self._config_reset_candidate = not isinstance(raw_group_config, list) or not raw_group_config
        self._config_full_reset_candidate = bool(
            getattr(self.config, "first_deploy", False)
        )
        self._config_reset_keys = {
            key
            for key in (
                "auto_review_groups",
                WELCOME_RULES_KEY,
                GLOBAL_POLICIES_KEY,
                "global_keyword_replies",
            )
            if (
                not normalize_welcome_rules(self.config.get(key))
                if key == WELCOME_RULES_KEY
                else not isinstance(self.config.get(key), list)
                or not self.config.get(key)
            )
        }
        self._config_reset_candidate = bool(self._config_reset_keys)
        self._config_backup: dict[str, Any] = {}
        self._config_backup_task: asyncio.Task[None] | None = None
        self._config_backup_dirty = False
        # Config migration runs before AstrBot loads the durable KV store. Do
        # not let startup defaults overwrite the last good snapshot.
        self._config_backup_ready = False
        self._moderation = ModerationWindows()
        self._ai_semaphore = asyncio.Semaphore(2)
        # Keep local OCR and image decoding from competing with the host for CPU.
        # Overload is deliberately fail-open: text rules and AI text review still run.
        self._media_semaphore = asyncio.Semaphore(1)
        self._media_tasks: set[asyncio.Task[Any]] = set()
        self._ai_warning_at = 0.0
        self._migrate_config()
        self._web = GroupAdminWeb(self, context)
        self.management = GroupManagement(self)
        self.commands = CommandPreferences(self)

    def _migrate_config(self) -> None:
        changed = False
        configured_welcome_rules = self.config.get(WELCOME_RULES_KEY)
        if configured_welcome_rules is None:
            configured_welcome_rules = self.config.get(LEGACY_WELCOME_RULES_KEY, [])
        normalized_welcome_rules = normalize_welcome_rules(configured_welcome_rules)
        if (
            normalized_welcome_rules != configured_welcome_rules
            or WELCOME_RULES_KEY not in self.config
        ):
            self.config[WELCOME_RULES_KEY] = normalized_welcome_rules
            changed = True
        if bool(self.config.get("mute_reply_at_member", False)):
            template = str(
                self.config.get(
                    "mute_success_message",
                    "已设置禁言，至 {expire_at}。",
                )
                or "已设置禁言，至 {expire_at}。"
            )
            if "{at_user}" not in template:
                self.config["mute_success_message"] = f"{{at_user}} {template}"
            self.config["mute_reply_at_member"] = False
            changed = True

        entries = self.config.get("auto_review_groups") or []
        entries_for_ai = entries if isinstance(entries, list) else []
        legacy_ai_entries = [
            entry
            for entry in entries_for_ai
            if isinstance(entry, dict)
            and any(
                key in entry
                for key in (
                    "ai_review_enabled",
                    "ai_review_provider_id",
                    "ai_review_fallback_provider_id",
                )
            )
        ]
        if not bool(self.config.get(GLOBAL_AI_MIGRATED_KEY, False)):
            global_values_are_defaults = not bool(
                self.config.get(GLOBAL_AI_ENABLED_KEY, False)
            ) and not str(self.config.get(GLOBAL_AI_PROVIDER_KEY) or "").strip() and not normalize_provider_ids(
                self.config.get(GLOBAL_AI_FALLBACKS_KEY)
            )
            if legacy_ai_entries and global_values_are_defaults:
                self.config[GLOBAL_AI_ENABLED_KEY] = any(
                    bool(entry.get("ai_review_enabled")) for entry in legacy_ai_entries
                )
                self.config[GLOBAL_AI_PROVIDER_KEY] = next(
                    (
                        str(entry.get("ai_review_provider_id") or "").strip()
                        for entry in legacy_ai_entries
                        if str(entry.get("ai_review_provider_id") or "").strip()
                    ),
                    "",
                )
                fallback_ids: list[str] = []
                for entry in legacy_ai_entries:
                    fallback_ids.extend(
                        normalize_provider_ids(entry.get("ai_review_fallback_provider_id"))
                    )
                self.config[GLOBAL_AI_FALLBACKS_KEY] = normalize_provider_ids(fallback_ids)
                changed = True
            self.config[GLOBAL_AI_MIGRATED_KEY] = True
            changed = True
        if GLOBAL_AI_ENABLED_KEY not in self.config:
            self.config[GLOBAL_AI_ENABLED_KEY] = False
            changed = True
        if GLOBAL_AI_PROVIDER_KEY not in self.config:
            self.config[GLOBAL_AI_PROVIDER_KEY] = ""
            changed = True
        if GLOBAL_AI_FALLBACKS_KEY not in self.config:
            self.config[GLOBAL_AI_FALLBACKS_KEY] = []
            changed = True
        if GLOBAL_AI_CONFIRM_FALLBACKS_KEY not in self.config:
            self.config[GLOBAL_AI_CONFIRM_FALLBACKS_KEY] = []
            changed = True
        # A previous WebUI stored global AI/OCR values inside every scoped
        # profile.  Keep the top-level value and remove only copies for which
        # a canonical top-level setting already exists.
        configured_profiles = self.config.get(GLOBAL_POLICIES_KEY)
        if isinstance(configured_profiles, list):
            for profile in configured_profiles:
                if not isinstance(profile, dict):
                    continue
                for key in GLOBAL_AI_POLICY_KEYS:
                    if key in self.config and key in profile:
                        profile.pop(key, None)
                        changed = True
        for key, default in (
            ("verification_message_recall_enabled", True),
            ("verification_message_timeout_seconds", 120),
            (GLOBAL_AI_TIMEOUT_KEY, AI_REVIEW_TOTAL_TIMEOUT_SECONDS),
            (GLOBAL_AI_CONFIRM_PROVIDER_KEY, ""),
            (GLOBAL_AI_CONFIRM_FALLBACKS_KEY, []),
            (GLOBAL_AI_IMAGES_KEY, False),
            (GLOBAL_AI_BLOCK_THRESHOLD_KEY, AI_REVIEW_DEFAULT_BLOCK_THRESHOLD),
            (GLOBAL_AI_ACTION_KEY, "record_only"),
            ("global_ai_reject_reply", "消息未通过 AI 内容审核，已撤回。"),
            ("global_ai_reject_at_member", True),
            ("global_message_reject_reply", "消息命中全局禁止关键词，已撤回。"),
            ("global_message_reject_at_member", True),
            (GLOBAL_IMAGE_KEYWORDS_KEY, ""),
            ("global_image_reject_reply", "图片文字命中全局禁止关键词，已撤回。"),
            ("global_image_reject_at_member", True),
            (GLOBAL_IMAGE_OCR_ENABLED_KEY, False),
            (GLOBAL_IMAGE_OCR_PROVIDER_KEY, ""),
            (GLOBAL_IMAGE_OCR_TIMEOUT_KEY, IMAGE_OCR_DEFAULT_TIMEOUT_SECONDS),
            (GLOBAL_IMAGE_OCR_MAX_IMAGES_KEY, IMAGE_OCR_DEFAULT_MAX_IMAGES),
            ("global_member_blacklist", ""),
            ("global_member_whitelist", ""),
            ("global_blacklist_reply", "成员命中群聊黑名单，消息已撤回。"),
            ("global_blacklist_at_member", True),
        ):
            if key not in self.config:
                self.config[key] = default
                changed = True
        normalized_fallbacks = normalize_provider_ids(
            self.config.get(GLOBAL_AI_FALLBACKS_KEY)
        )
        if normalized_fallbacks != self.config.get(GLOBAL_AI_FALLBACKS_KEY):
            self.config[GLOBAL_AI_FALLBACKS_KEY] = normalized_fallbacks
            changed = True
        normalized_confirm_fallbacks = normalize_provider_ids(
            self.config.get(GLOBAL_AI_CONFIRM_FALLBACKS_KEY)
        )
        if normalized_confirm_fallbacks != self.config.get(
            GLOBAL_AI_CONFIRM_FALLBACKS_KEY
        ):
            self.config[GLOBAL_AI_CONFIRM_FALLBACKS_KEY] = normalized_confirm_fallbacks
            changed = True
        for entry in legacy_ai_entries:
            for key in (
                "ai_review_enabled",
                "ai_review_provider_id",
                "ai_review_fallback_provider_id",
            ):
                if key in entry:
                    entry.pop(key, None)
                    changed = True
        primary_provider = str(self.config.get(GLOBAL_AI_PROVIDER_KEY) or "").strip()
        filtered_fallbacks = [
            provider_id
            for provider_id in normalize_provider_ids(
                self.config.get(GLOBAL_AI_FALLBACKS_KEY)
            )
            if provider_id != primary_provider
        ]
        if filtered_fallbacks != self.config.get(GLOBAL_AI_FALLBACKS_KEY):
            self.config[GLOBAL_AI_FALLBACKS_KEY] = filtered_fallbacks
            changed = True
        confirm_provider = str(
            self.config.get(GLOBAL_AI_CONFIRM_PROVIDER_KEY) or ""
        ).strip()
        filtered_confirm_fallbacks = [
            provider_id
            for provider_id in normalize_provider_ids(
                self.config.get(GLOBAL_AI_CONFIRM_FALLBACKS_KEY)
            )
            if provider_id
            not in {
                confirm_provider,
                primary_provider,
                *filtered_fallbacks,
            }
        ]
        if filtered_confirm_fallbacks != self.config.get(
            GLOBAL_AI_CONFIRM_FALLBACKS_KEY
        ):
            self.config[GLOBAL_AI_CONFIRM_FALLBACKS_KEY] = filtered_confirm_fallbacks
            changed = True
        if not isinstance(entries, list):
            if changed:
                self._save_config()
            return
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            template_key = str(entry.get("__template_key") or "").strip()
            if not template_key:
                entry["__template_key"] = GROUP_TEMPLATE_KEY
                if entry.get("template") == GROUP_TEMPLATE_KEY:
                    entry.pop("template")
                changed = True
            elif template_key != GROUP_TEMPLATE_KEY:
                self.logger.warning("保留未知的群审核配置模板：%s", template_key)

            if "reject_keywords" not in entry:
                entry["reject_keywords"] = str(
                    entry.pop("uid_reject_keywords", "") or ""
                )
                changed = True
            for key, default in (
                ("uid_check_enabled", True),
                ("uid_exists_auto_approve", False),
                ("approve_keywords", ""),
                ("condition_logic", "all"),
                (
                    "fallback_action",
                    "decline" if entry.get("uid_review_enabled") else "pending",
                ),
                ("fallback_human_verify_enabled", False),
                ("moderation_enabled", False),
                ("moderation_exempt_admins", True),
                ("member_blacklist", ""),
                ("member_whitelist", ""),
                ("blacklist_reply", "成员命中本群黑名单，消息已撤回。"),
                ("blacklist_at_member", True),
                ("message_reject_keywords", ""),
                ("message_reject_reply", "消息命中本群禁止关键词，已撤回。"),
                ("message_reject_at_member", True),
                ("image_keyword_review_enabled", False),
                ("image_reject_keywords", ""),
                ("image_reject_reply", "图片文字命中本群禁止关键词，已撤回。"),
                ("image_reject_at_member", True),
                ("image_spam_enabled", False),
                ("image_spam_count", 5),
                ("image_spam_window_seconds", 15),
                ("image_spam_group_min_members", 2),
                ("image_spam_recall_count", 5),
                ("image_spam_reply", "检测到连续发送图片或表情，相关消息已撤回。"),
                ("image_spam_at_member", True),
                ("repeat_review_enabled", False),
                ("repeat_count", 4),
                ("repeat_window_seconds", 30),
                ("repeat_mute_min_seconds", 60),
                ("repeat_mute_max_seconds", 600),
                ("repeat_reply", "检测到集中复读，已随机禁言一名参与者。"),
                ("repeat_at_member", True),
                ("bilibili_uids", ""),
                ("bilibili_dynamic_enabled", False),
                ("bilibili_live_enabled", False),
                ("keyword_replies", []),
            ):
                if key not in entry:
                    entry[key] = default
                    changed = True
        if changed:
            self._save_config()

    def _save_config(self) -> None:
        """Save config and schedule a durable, bounded join-config snapshot."""

        self.config.save_config()
        if self._config_backup_ready:
            # A post-startup save is an explicit user/config-manager write;
            # an empty list must not be mistaken for an update reset later.
            self._config_reset_candidate = False
            self._config_full_reset_candidate = False
            self._config_reset_keys.clear()
            self._schedule_config_backup()

    def _config_backup_payload(self) -> dict[str, Any] | None:
        entries = self.config.get("auto_review_groups")
        payload: dict[str, Any] = {}
        if isinstance(entries, list):
            payload["auto_review_groups"] = copy.deepcopy(
                entries[:CONFIG_BACKUP_GROUP_LIMIT]
            )
        welcome = self.config.get(WELCOME_RULES_KEY)
        if isinstance(welcome, list):
            payload[WELCOME_RULES_KEY] = copy.deepcopy(
                welcome[:CONFIG_BACKUP_WELCOME_LIMIT]
            )
        profiles = self.config.get(GLOBAL_POLICIES_KEY)
        if isinstance(profiles, list):
            payload[GLOBAL_POLICIES_KEY] = copy.deepcopy(
                profiles[:CONFIG_BACKUP_PROFILE_LIMIT]
            )
        keyword_replies = self.config.get("global_keyword_replies")
        if isinstance(keyword_replies, list):
            payload["global_keyword_replies"] = copy.deepcopy(
                keyword_replies[:CONFIG_BACKUP_KEYWORD_REPLY_LIMIT]
            )
            for key, maximum in (
                ("keyword_reply_cooldown_seconds", 3_600),
                ("keyword_reply_recall_seconds", 120),
            ):
                if key in self.config:
                    payload[key] = self._bounded_int(
                        self.config.get(key), 0, 0, maximum
                    )
        global_settings = self._normalize_config_backup_globals(
            {
                key: self.config.get(key)
                for key in CONFIG_BACKUP_GLOBAL_KEYS
                if key in self.config
            }
        )
        if global_settings:
            payload["global_settings"] = global_settings
        return payload or None

    def _schedule_config_backup(self) -> None:
        self._config_backup_dirty = True
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        task = self._config_backup_task
        if task is not None and not task.done():
            return
        self._config_backup_task = loop.create_task(
            self._save_config_backup_later(),
            name="qqgroup-admin-config-backup",
        )

    async def _save_config_backup_later(self) -> None:
        # ponytail: coalesce bursty WebUI/whitelist saves into one bounded KV write.
        while self._config_backup_dirty:
            self._config_backup_dirty = False
            await asyncio.sleep(0.2)
            await self._save_config_backup()

    @classmethod
    def _normalize_config_backup_globals(cls, value: Any) -> dict[str, Any]:
        if not isinstance(value, dict):
            return {}
        result: dict[str, Any] = {}
        for key in CONFIG_BACKUP_GLOBAL_KEYS:
            if key not in value:
                continue
            default = (
                GLOBAL_POLICY_DEFAULTS[key]
                if key in GLOBAL_POLICY_DEFAULTS
                else CONFIG_BACKUP_RUNTIME_DEFAULTS[key]
            )
            raw = value[key]
            if key in {GLOBAL_AI_FALLBACKS_KEY, GLOBAL_AI_CONFIRM_FALLBACKS_KEY}:
                result[key] = normalize_provider_ids(raw)
            elif isinstance(default, bool):
                if isinstance(raw, bool):
                    result[key] = raw
            elif isinstance(default, int):
                result[key] = cls._bounded_int(
                    raw,
                    default,
                    0,
                    CONFIG_BACKUP_GLOBAL_INT_MAX,
                )
            elif isinstance(default, str):
                text = str(raw or "")
                limit = (
                    CONFIG_BACKUP_GLOBAL_REPLY_LIMIT
                    if key.endswith("_reply") or key == "mute_success_message"
                    else CONFIG_BACKUP_GLOBAL_TEXT_LIMIT
                )
                result[key] = text[:limit]
        return result

    @classmethod
    def _config_value_is_default(cls, key: str, value: Any) -> bool:
        default = (
            GLOBAL_POLICY_DEFAULTS[key]
            if key in GLOBAL_POLICY_DEFAULTS
            else CONFIG_BACKUP_RUNTIME_DEFAULTS[key]
        )
        if key in {GLOBAL_AI_FALLBACKS_KEY, GLOBAL_AI_CONFIRM_FALLBACKS_KEY}:
            return normalize_provider_ids(value) == normalize_provider_ids(default)
        if isinstance(default, bool):
            return not isinstance(value, bool) or value == default
        if isinstance(default, int):
            try:
                return int(value) == default
            except (TypeError, ValueError):
                return True
        if isinstance(default, str):
            return not isinstance(value, str) or value == default
        return False

    async def _save_config_backup(self) -> None:
        payload = self._config_backup_payload()
        if payload is None:
            return
        self._config_backup = payload
        try:
            setter = getattr(self, "put_kv_data", None)
            if setter is not None:
                await setter(CONFIG_BACKUP_KEY, payload)
        except Exception as exc:  # noqa: BLE001 - backup must not break config saves
            self.logger.warning("保存入群审核配置快照失败：%s", exc)

    async def _restore_config_backup(self) -> bool:
        if not (self._config_reset_candidate or self._config_full_reset_candidate):
            return False
        restored: dict[str, int] = {}
        candidates = (
            ("auto_review_groups", CONFIG_BACKUP_GROUP_LIMIT),
            (WELCOME_RULES_KEY, CONFIG_BACKUP_WELCOME_LIMIT),
            (GLOBAL_POLICIES_KEY, CONFIG_BACKUP_PROFILE_LIMIT),
            ("global_keyword_replies", CONFIG_BACKUP_KEYWORD_REPLY_LIMIT),
        )
        keyword_reset = "global_keyword_replies" in self._config_reset_keys
        for key, limit in candidates:
            current = self.config.get(key)
            backup = self._config_backup.get(key)
            # AstrBot fills a missing template_list with its [] default. Treat
            # an empty list as a reset only when a non-empty durable snapshot
            # exists; an intentional empty save snapshots [] and is preserved.
            reset_key = key in self._config_reset_keys or (
                key == "auto_review_groups" and self._config_reset_candidate
            )
            if (
                not reset_key
                or not isinstance(backup, list)
                or not backup
                or (isinstance(current, list) and current)
            ):
                continue
            self.config[key] = copy.deepcopy(backup[:limit])
            restored[key] = len(self.config[key])
        # A schema reset clears the keyword list and normally resets its two
        # scalar controls. Restore them only with a non-empty rule snapshot;
        # an explicitly saved empty list remains empty.
        keyword_backup = self._config_backup.get("global_keyword_replies")
        if keyword_reset and isinstance(keyword_backup, list) and keyword_backup:
            for key, maximum in (
                ("keyword_reply_cooldown_seconds", 3_600),
                ("keyword_reply_recall_seconds", 120),
            ):
                if key in self._config_backup:
                    self.config[key] = self._bounded_int(
                        self._config_backup.get(key), 0, 0, maximum
                    )
        restored_globals = 0
        global_backup = self._normalize_config_backup_globals(
            self._config_backup.get("global_settings")
        )
        if global_backup:
            for key, value in global_backup.items():
                current = self.config.get(key)
                if key not in self.config or self._config_value_is_default(key, current):
                    self.config[key] = copy.deepcopy(value)
                    restored_globals += 1
        if not restored and not restored_globals:
            return False
        self.config.save_config()
        self._config_reset_keys.difference_update(restored)
        self._config_reset_candidate = bool(self._config_reset_keys)
        self._config_full_reset_candidate = False
        if "auto_review_groups" in restored:
            self.logger.warning(
                "检测到插件配置被重建，已从持久快照恢复 %d 个入群审核群配置",
                restored["auto_review_groups"],
            )
        return True

    async def initialize(self) -> None:
        await self._load_state()
        await self._restore_config_backup()
        self._config_backup_ready = True
        await self._save_config_backup()
        self._web.register_routes()
        self._patch_qq_clients()
        if self._review_task is None or self._review_task.done():
            self._review_task = asyncio.create_task(
                self._uid_review_loop(),
                name="qqgroup-admin-uid-review",
            )
        if self._bilibili_task is None or self._bilibili_task.done():
            self._bilibili_task = asyncio.create_task(
                self._bilibili_loop(),
                name="qqgroup-admin-bilibili-push",
            )

    async def terminate(self) -> None:
        if self._review_task:
            self._review_task.cancel()
            with suppress(asyncio.CancelledError):
                await self._review_task
            self._review_task = None
        if self._bilibili_task:
            self._bilibili_task.cancel()
            with suppress(asyncio.CancelledError):
                await self._bilibili_task
            self._bilibili_task = None
        recall_tasks = tuple(self._recall_tasks)
        for task in recall_tasks:
            task.cancel()
        if recall_tasks:
            await asyncio.gather(*recall_tasks, return_exceptions=True)
        self._recall_tasks.clear()
        self._verification_recall_tasks.clear()
        media_tasks = tuple(self._media_tasks)
        for task in media_tasks:
            task.cancel()
        if media_tasks:
            await asyncio.gather(*media_tasks, return_exceptions=True)
        self._media_tasks.clear()
        self._bilibili_logins.clear()
        self._keyword_reply_ready_at.clear()
        self._approval_contexts.clear()
        self._welcome_sent_at.clear()
        self._welcome_pending.clear()
        self._welcome_inflight.clear()
        self._welcome_poll_warning_at.clear()
        self._welcome_poll_cursors.clear()
        if self._violation_flush_task:
            self._violation_flush_task.cancel()
            with suppress(asyncio.CancelledError):
                await self._violation_flush_task
            self._violation_flush_task = None
        if self._violation_state_dirty:
            try:
                await self._save_state()
            except Exception as exc:  # noqa: BLE001 - shutdown must continue
                self.logger.warning("退出时保存违规记录失败：%s", exc)
        backup_task = self._config_backup_task
        if backup_task is not None and not backup_task.done():
            with suppress(asyncio.CancelledError):
                await backup_task
        elif backup_task is None or backup_task.cancelled() or backup_task.exception():
            await self._save_config_backup()
        self._config_backup_task = None
        for client, previous in self._patched_clients.items():
            handler = getattr(client, "on_interaction_create", None)
            if getattr(handler, "__qqgroup_admin_owner__", None) is self:
                if previous is None:
                    delattr(client, "on_interaction_create")
                else:
                    client.on_interaction_create = previous
        self._patched_clients.clear()
        for client, previous in self._patched_member_clients.items():
            handler = getattr(client, "on_group_member_add", None)
            if getattr(handler, "__qqgroup_admin_owner__", None) is self:
                if previous is None:
                    delattr(client, "on_group_member_add")
                else:
                    client.on_group_member_add = previous
        self._patched_member_clients.clear()
        for client, previous in self._patched_connect_clients.items():
            handler = getattr(client, "bot_connect", None)
            if getattr(handler, "__qqgroup_admin_owner__", None) is self:
                if previous is None:
                    with suppress(AttributeError):
                        delattr(client, "bot_connect")
                else:
                    client.bot_connect = previous
        self._patched_connect_clients.clear()
        for connection, previous in self._patched_connection_connects.items():
            handler = getattr(connection, "_connect", None)
            if getattr(handler, "__qqgroup_admin_owner__", None) is self:
                connection._connect = previous
        self._patched_connection_connects.clear()
        for platform, previous in self._patched_platform_senders.items():
            handler = getattr(platform, "send_by_session", None)
            if getattr(handler, "__qqgroup_admin_owner__", None) is self:
                if previous is None:
                    with suppress(AttributeError):
                        delattr(platform, "send_by_session")
                else:
                    platform.send_by_session = previous
        self._patched_platform_senders.clear()

    async def _load_state(self) -> None:
        getter = getattr(self, "get_kv_data", None)
        if getter:
            self.management.load(await getter(BLOCKLIST_KEY, {}))
            await self.commands.load()
        value = await getter(STATE_KEY, {}) if getter else {}
        if not isinstance(value, dict):
            self.logger.warning("QQ群管理持久状态格式错误，已忽略")
            value = {}
        self._uid_bindings, bindings_trimmed = self._bounded_identity_state(
            value.get("uid_bindings"), MAX_UID_BINDINGS, ("last_seen_at", "bound_at")
        )
        self._suspicious_members, suspicious_trimmed = self._bounded_identity_state(
            value.get("suspicious_members"),
            MAX_SUSPICIOUS_MEMBERS,
            ("created_at",),
        )
        self._rebuild_uid_binding_index()
        if bindings_trimmed or suspicious_trimmed:
            self._violation_state_dirty = True
        records = value.get("violation_records")
        if isinstance(records, list):
            loaded_records = [
                dict(item)
                for item in records[-2_000:]
                if isinstance(item, dict)
            ]
            seen_ids: set[str] = set()
            migrated = False
            for record in loaded_records:
                migrated = self._normalize_violation_record(record, seen_ids) or migrated
            self._violation_records = loaded_records
            if migrated:
                self._violation_state_dirty = True
        bili = value.get("bilibili")
        if isinstance(bili, dict):
            self._bilibili_state = {
                "live": valid_state_dict(bili.get("live")),
                "dynamic": valid_state_dict(bili.get("dynamic")),
            }
        backup = value.get("config_backup")
        if getter:
            durable_backup = await getter(CONFIG_BACKUP_KEY, None)
            if isinstance(durable_backup, dict):
                backup = durable_backup
        if isinstance(backup, dict):
            loaded_backup: dict[str, Any] = {}
            entries = backup.get("auto_review_groups")
            if isinstance(entries, list):
                loaded_backup["auto_review_groups"] = copy.deepcopy(
                    entries[:CONFIG_BACKUP_GROUP_LIMIT]
                )
            for key, limit in (
                (WELCOME_RULES_KEY, CONFIG_BACKUP_WELCOME_LIMIT),
                (GLOBAL_POLICIES_KEY, CONFIG_BACKUP_PROFILE_LIMIT),
                ("global_keyword_replies", CONFIG_BACKUP_KEYWORD_REPLY_LIMIT),
            ):
                item = backup.get(key)
                if isinstance(item, list):
                    loaded_backup[key] = copy.deepcopy(item[:limit])
            for key in (
                "keyword_reply_cooldown_seconds",
                "keyword_reply_recall_seconds",
            ):
                if key in backup:
                    loaded_backup[key] = backup[key]
            global_settings = self._normalize_config_backup_globals(
                backup.get("global_settings")
            )
            if global_settings:
                loaded_backup["global_settings"] = global_settings
            if loaded_backup:
                self._config_backup = loaded_backup
        if self._violation_state_dirty:
            await self._save_state()

    @staticmethod
    def _identity_state_timestamp(
        item: Any,
        fields: tuple[str, ...],
    ) -> int:
        if not isinstance(item, dict):
            return 0
        timestamp = 0
        for field in fields:
            try:
                timestamp = max(timestamp, int(item.get(field) or 0))
            except (TypeError, ValueError):
                continue
        return max(0, timestamp)

    @classmethod
    def _bounded_identity_state(
        cls,
        value: Any,
        limit: int,
        timestamp_fields: tuple[str, ...],
    ) -> tuple[dict[str, dict[str, Any]], bool]:
        state = valid_state_dict(value)
        if len(state) <= limit:
            return state, False
        # Keep the newest entries while retaining insertion order for equal
        # timestamps.  The state is capped before any WebUI query or save.
        ranked = sorted(
            enumerate(state.items()),
            key=lambda item: (
                cls._identity_state_timestamp(item[1][1], timestamp_fields),
                item[0],
            ),
            reverse=True,
        )
        return dict(item for _, item in ranked[:limit]), True

    @staticmethod
    def _binding_member_pairs(
        uid: str,
        binding: Any,
    ) -> list[tuple[tuple[str, str], str]]:
        if not isinstance(binding, dict):
            return []
        pairs: list[tuple[tuple[str, str], str]] = []
        members = binding.get("members")
        if isinstance(members, dict):
            for group_openid, member_openid in members.items():
                group = str(group_openid or "").strip()
                member = str(member_openid or "").strip()
                if group and member:
                    pairs.append(((group, member), uid))
        member_openid = str(binding.get("member_openid") or "").strip()
        if member_openid:
            for group_openid in binding.get("groups") or []:
                group = str(group_openid or "").strip()
                if group:
                    pair = ((group, member_openid), uid)
                    if pair not in pairs:
                        pairs.append(pair)
        return pairs

    def _rebuild_uid_binding_index(self) -> None:
        index: dict[tuple[str, str], str] = {}
        for uid, binding in self._uid_bindings.items():
            normalized_uid = str(uid)
            for key, mapped_uid in self._binding_member_pairs(normalized_uid, binding):
                index.setdefault(key, mapped_uid)
        self._uid_binding_members = index
        self._uid_binding_index_source = self._uid_bindings
        self._uid_binding_index_count = len(self._uid_bindings)
        self._uid_binding_index_size = len(self._uid_bindings)

    def _index_uid_binding(self, uid: str, binding: Any) -> None:
        # A UID update can remove a member mapping from an older group entry.
        for key, mapped_uid in tuple(self._uid_binding_members.items()):
            if mapped_uid == uid:
                self._uid_binding_members.pop(key, None)
        for key, mapped_uid in self._binding_member_pairs(uid, binding):
            self._uid_binding_members[key] = mapped_uid
        self._uid_binding_index_source = self._uid_bindings
        self._uid_binding_index_size = len(self._uid_bindings)

    def _trim_uid_bindings(self) -> bool:
        if len(self._uid_bindings) <= MAX_UID_BINDINGS:
            return False
        self._uid_bindings, trimmed = self._bounded_identity_state(
            self._uid_bindings,
            MAX_UID_BINDINGS,
            ("last_seen_at", "bound_at"),
        )
        self._rebuild_uid_binding_index()
        return trimmed

    def _trim_suspicious_members(self) -> bool:
        if len(self._suspicious_members) <= MAX_SUSPICIOUS_MEMBERS:
            return False
        self._suspicious_members, trimmed = self._bounded_identity_state(
            self._suspicious_members,
            MAX_SUSPICIOUS_MEMBERS,
            ("created_at",),
        )
        return trimmed

    @staticmethod
    def _normalize_violation_record(
        record: dict[str, Any], seen_ids: set[str] | None = None
    ) -> bool:
        """Backfill stable review metadata while accepting older state files."""

        changed = False
        seen_ids = seen_ids if seen_ids is not None else set()
        record_id = str(record.get("record_id") or "").strip()
        if not record_id or len(record_id) > 64 or record_id in seen_ids:
            record_id = secrets.token_urlsafe(12)
            while record_id in seen_ids:
                record_id = secrets.token_urlsafe(12)
            record["record_id"] = record_id
            changed = True
        elif record.get("record_id") != record_id:
            record["record_id"] = record_id
            changed = True
        seen_ids.add(record_id)
        status = str(record.get("review_status") or "").strip()
        if status not in VIOLATION_REVIEW_STATUSES:
            status = "pending"
            changed = True
        if record.get("review_status") != status:
            record["review_status"] = status
            changed = True
        reviewed_at = record.get("reviewed_at")
        try:
            reviewed_at = max(0, int(reviewed_at or 0))
        except (TypeError, ValueError):
            reviewed_at = 0
        if status == "pending":
            reviewed_at = 0
        if record.get("reviewed_at") != reviewed_at:
            record["reviewed_at"] = reviewed_at
            changed = True
        return changed

    async def _save_state(self) -> None:
        setter = getattr(self, "put_kv_data", None)
        if setter is None:
            return
        # Bound legacy/direct writes before serializing the KV payload.
        if (
            self._uid_binding_index_source is not self._uid_bindings
            or self._uid_binding_index_size != len(self._uid_bindings)
        ):
            self._rebuild_uid_binding_index()
        self._trim_uid_bindings()
        self._trim_suspicious_members()
        async with self._state_lock:
            await setter(
                STATE_KEY,
                {
                    "uid_bindings": self._uid_bindings,
                    "suspicious_members": self._suspicious_members,
                    "violation_records": self._violation_records[-2_000:],
                    "bilibili": self._bilibili_state,
                },
            )
            self._violation_state_dirty = False

    async def _flush_violation_state_later(self, delay: float) -> None:
        """Flush throttled violation records without writing on every message."""

        try:
            await asyncio.sleep(max(0.05, float(delay)))
            if self._violation_state_dirty:
                await self._save_state()
                self._last_violation_state_save_at = time.monotonic()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - moderation remains fail-open
            self.logger.warning("延迟保存违规记录失败：%s", exc)
        finally:
            self._violation_flush_task = None

    def _schedule_violation_state_flush(self) -> None:
        if (
            self._violation_flush_task is not None
            and not self._violation_flush_task.done()
        ):
            return
        delay = max(
            0.05,
            5 - (time.monotonic() - self._last_violation_state_save_at),
        )
        self._violation_flush_task = asyncio.create_task(
            self._flush_violation_state_later(delay),
            name="qqgroup-admin-violation-flush",
        )

    @filter.on_platform_loaded()
    async def on_platform_loaded(self) -> None:
        self._patch_qq_clients()

    def _context(self, event: AstrMessageEvent) -> tuple[Any, str, str]:
        raw = event.message_obj.raw_message
        group_openid = str(getattr(raw, "group_openid", "") or self._raw_data(event).get("group_openid") or "")
        member_openid = str(self._author(event).get("member_openid") or "")
        if not group_openid or not member_openid:
            raise ValueError("当前会话是 QQ 频道而不是 QQ 群聊")
        return raw, group_openid, member_openid

    def _client(self, event: AstrMessageEvent) -> Any:
        platform = self.context.get_platform_inst(event.get_platform_id())
        client = (
            platform.get_client()
            if platform and hasattr(platform, "get_client")
            else None
        )
        client = client or getattr(event, "bot", None)
        if client is None:
            raise RuntimeError("无法取得 AstrBot QQ 官方客户端")
        return client

    def _api(self, event: AstrMessageEvent) -> QQGroupAPI:
        return QQGroupAPI(self._client(event))

    @staticmethod
    def _mention(member_openid: str) -> str:
        value = str(member_openid or "").strip()
        if value.lower() in {"all", "everyone"} or not re.fullmatch(
            r"[A-Za-z0-9_-]{1,128}", value
        ):
            return ""
        return f'<qqbot-at-user id="{value}" />'

    @staticmethod
    def _without_qq_mentions(text: str) -> str:
        # Only trusted At components and {at_user} can introduce mentions.
        return re.sub(
            r"<qqbot-at-(?:user|everyone)\b[^>]*>|<@!?[\w-]+>|@everyone\b",
            "",
            text,
            flags=re.IGNORECASE,
        )

    def _next_outbound_message_seq(self) -> int:
        self._outbound_message_seq += 1
        if self._outbound_message_seq >= MESSAGE_SEQ_MAX:
            self._outbound_message_seq = 1
        return self._outbound_message_seq

    async def _send_group_text(
        self,
        client: Any,
        group_openid: str,
        text: str,
        *,
        message_id: str = "",
        msg_seq: int | None = None,
        policy_auto_recall: bool = True,
    ) -> Any:
        kwargs: dict[str, Any] = {
            "group_openid": group_openid,
            "msg_type": 0,
            "content": text[:1000],
        }
        if message_id:
            kwargs["msg_id"] = message_id
        if msg_seq is not None:
            kwargs["msg_seq"] = int(msg_seq)
        sent = await client.api.post_group_message(**kwargs)
        if policy_auto_recall:
            self._schedule_policy_recall(client, group_openid, sent)
        return sent

    async def _send_group_markdown(
        self,
        client: Any,
        group_openid: str,
        text: str,
        *,
        message_id: str = "",
        keyboard: dict[str, Any] | None = None,
        msg_seq: int | None = None,
        policy_auto_recall: bool = True,
    ) -> Any:
        kwargs: dict[str, Any] = {
            "group_openid": group_openid,
            "msg_type": 2,
            "markdown": {"content": text[:4000]},
        }
        if keyboard:
            kwargs["keyboard"] = keyboard
        if message_id:
            kwargs["msg_id"] = message_id
        if msg_seq is not None:
            kwargs["msg_seq"] = int(msg_seq)
        sent = await client.api.post_group_message(**kwargs)
        if policy_auto_recall:
            self._schedule_policy_recall(client, group_openid, sent)
        return sent

    def _schedule_policy_recall(
        self,
        client: Any,
        group_openid: str,
        sent: Any,
        *,
        event: AstrMessageEvent | None = None,
    ) -> None:
        delay = getattr(event, "_qqgroup_admin_reply_delay", None)
        if delay is None:
            policy = self._global_policy_for_group(group_openid)
            delay = self._bounded_int(
                self._policy_value(policy, "bot_message_recall_seconds"), 0, 0, 120
            )
        raw_message_id = (
            sent
            if isinstance(sent, str)
            else sent.get("id")
            if isinstance(sent, dict)
            else getattr(sent, "id", "")
        )
        message_id = str(raw_message_id or "")
        if delay and message_id:
            self._schedule_recall(
                client,
                group_openid,
                message_id,
                delay,
                "bot-message",
            )

    @filter.on_decorating_result()
    async def track_core_group_reply_recall(self, event: AstrMessageEvent) -> None:
        """Prepare QQ mentions and capture IDs from AstrBot's sender."""

        platform_name = str(event.get_platform_name() or "").strip().lower()
        raw = getattr(getattr(event, "message_obj", None), "raw_message", None)
        group_openid = str(
            getattr(raw, "group_openid", "")
            or (raw.get("group_openid") if isinstance(raw, dict) else "")
            or ""
        )
        post_send_one = getattr(event, "_post_send_one", None)
        if (
            platform_name not in QQ_PLATFORM_NAMES
            or not group_openid
            or not callable(post_send_one)
            or getattr(event, "_qqgroup_admin_recall_wrapped", False)
        ):
            return

        try:
            client = self._client(event)
        except Exception:  # noqa: BLE001 - adapter compatibility
            client = getattr(event, "bot", None)

        async def send_and_schedule(
            message_to_send: Any,
            *args: Any,
            **kwargs: Any,
        ) -> Any:
            rendered = self._qq_mention_chain(message_to_send)
            if rendered is not None:
                message_to_send.chain = rendered
                message_to_send.use_markdown_ = True
                if getattr(event, "send_buffer", None) is not None:
                    event.send_buffer.use_markdown_ = True
            sent = await post_send_one(message_to_send, *args, **kwargs)
            if client is not None:
                try:
                    self._schedule_policy_recall(client, group_openid, sent, event=event)
                except Exception as exc:  # noqa: BLE001 - never block a core reply
                    self.logger.debug("AstrBot 核心消息自动撤回调度失败：%s", exc)
            return sent

        event._post_send_one = send_and_schedule
        # AstrBot reuses plain_text as content if QQ rejects native Markdown.
        # Keep mentions in payload.markdown only, never in the text fallback.
        fallback = getattr(event, "_send_with_markdown_fallback", None)
        if callable(fallback):

            async def send_with_plain_fallback(send_func, payload, plain_text, *args, **kwargs):
                if payload.get("markdown") and "<qqbot-at-user" in (plain_text or ""):
                    plain_text = self._without_qq_mentions(plain_text).strip()
                if args:
                    return await fallback(send_func, payload, plain_text, *args, **kwargs)
                return await fallback(
                    send_func=send_func,
                    payload=payload,
                    plain_text=plain_text,
                    **kwargs,
                )

            event._send_with_markdown_fallback = send_with_plain_fallback
        event._qqgroup_admin_recall_wrapped = True

    def _qq_mention_chain(self, message: Any) -> list[Any] | None:
        """Render user At components in text replies, leaving rich chains to QQ."""
        chain = getattr(message, "chain", None)
        if not isinstance(chain, (list, tuple)) or not any(
            self._is_user_at_component(part) for part in chain
        ):
            return None
        rendered = []
        plain = []
        for component in chain:
            if isinstance(component, getattr(Comp, "Plain", ())):
                plain.append(component.text)
            elif self._is_user_at_component(component):
                mention = self._mention(getattr(component, "qq", ""))
                if mention:
                    if plain:
                        rendered.append(Comp.Plain(self._without_qq_mentions("".join(plain))))
                        plain.clear()
                    rendered.append(Comp.Plain(mention))
            elif type(component).__name__ == "Reply":
                rendered.append(component)
            else:
                return None
        if plain:
            rendered.append(Comp.Plain(self._without_qq_mentions("".join(plain))))
        return rendered

    @staticmethod
    def _is_user_at_component(component: Any) -> bool:
        at_type = getattr(Comp, "At", ())
        at_all_type = getattr(Comp, "AtAll", ())
        return isinstance(component, at_type) and not (
            at_all_type and isinstance(component, at_all_type)
        )

    @staticmethod
    def _is_group_session(session: Any) -> bool:
        message_type = getattr(session, "message_type", None)
        value = getattr(message_type, "value", message_type)
        return str(value or "").strip().lower() in {
            "groupmessage",
            "group_message",
            "group",
        }

    @staticmethod
    def _platform_session_message_id(platform: Any, session_id: str) -> str:
        cached = getattr(platform, "_session_last_message_id", None)
        if isinstance(cached, dict):
            return str(cached.get(session_id) or "")
        return ""

    async def _send_session_mention(
        self,
        platform: Any,
        session: Any,
        message_chain: Any,
    ) -> bool:
        """Send tool/session mentions through QQ's Markdown group endpoint."""

        if not self._is_group_session(session):
            return False
        group_openid = str(getattr(session, "session_id", "") or "").strip()
        if not group_openid:
            return False
        scene_map = getattr(platform, "_session_scene", None)
        scene = scene_map.get(group_openid) if isinstance(scene_map, dict) else ""
        if scene and scene != "group":
            return False
        rendered = self._qq_mention_chain(message_chain)
        if rendered is None:
            return False
        text = "".join(part.text for part in rendered if isinstance(part, Comp.Plain))
        if not text.strip():
            raise ValueError("没有可发送的 QQ 群成员艾特或正文")
        try:
            client = platform.get_client()
        except Exception:  # noqa: BLE001 - adapter compatibility
            client = getattr(platform, "client", None)
        if client is None:
            return False
        previous_id = self._platform_session_message_id(platform, group_openid)
        allow_proactive = bool(
            scene == "group"
            and getattr(platform, "_allow_group_proactive_send", False)
        )
        if not previous_id and not allow_proactive:
            return False
        sent = await self._send_mention_markdown(
            client,
            group_openid,
            text,
            message_id="" if allow_proactive else previous_id,
            msg_seq=self._next_outbound_message_seq(),
            policy_auto_recall=False,
        )
        sent_id = str(
            (sent.get("id") if isinstance(sent, dict) else getattr(sent, "id", "")) or ""
        )
        if sent_id:
            remember = getattr(platform, "remember_session_message_id", None)
            if callable(remember):
                with suppress(Exception):
                    remember(group_openid, sent_id)
        try:
            self._schedule_policy_recall(client, group_openid, sent)
        except Exception as exc:  # noqa: BLE001 - recall must not duplicate sends
            self.logger.debug("QQ 会话消息自动撤回调度失败：%s", exc)
        return True

    def _schedule_platform_session_recall(
        self,
        platform: Any,
        session: Any,
        previous_id: str,
        sent: Any,
    ) -> None:
        group_openid = str(getattr(session, "session_id", "") or "").strip()
        if not group_openid or not self._is_group_session(session):
            return
        sent_id = str(
            (sent.get("id") if isinstance(sent, dict) else getattr(sent, "id", "")) or ""
        )
        if not sent_id:
            current_id = self._platform_session_message_id(platform, group_openid)
            if current_id and current_id != previous_id:
                sent_id = current_id
        if not sent_id or sent_id == previous_id:
            return
        try:
            client = platform.get_client()
            self._schedule_policy_recall(client, group_openid, sent_id)
        except Exception as exc:  # noqa: BLE001 - core sending must continue
            self.logger.debug("QQ 会话消息自动撤回调度失败：%s", exc)

    def _patch_qq_platform_sender(self, platform: Any) -> None:
        meta = getattr(platform, "meta", None)
        platform_name = ""
        if callable(meta):
            with suppress(Exception):
                platform_name = str(getattr(meta(), "name", "") or "").strip().lower()
        if platform_name not in QQ_PLATFORM_NAMES:
            return
        existing = getattr(platform, "send_by_session", None)
        if not callable(existing):
            return
        owner = getattr(existing, "__qqgroup_admin_owner__", None)
        if owner is self:
            self._patched_platform_senders.setdefault(
                platform,
                getattr(existing, "__qqgroup_admin_previous__", None),
            )
            return
        if owner is not None:
            existing = getattr(existing, "__qqgroup_admin_previous__", existing)
        if not callable(existing):
            return

        async def send_by_session(
            session: Any,
            message_chain: Any,
            bound_platform: Any = platform,
            previous_sender: Any = existing,
        ) -> Any:
            # With isolated conversations the session is senderID_groupID.
            # Only resolve to a group actually known to this QQ adapter.
            if self._is_group_session(session):
                session_id = str(getattr(session, "session_id", "") or "")
                scenes = getattr(bound_platform, "_session_scene", None)
                group_id = session_id.rsplit("_", 1)[-1]
                if (
                    isinstance(scenes, dict)
                    and session_id not in scenes
                    and scenes.get(group_id) == "group"
                ):
                    session = copy.copy(session)
                    session.session_id = group_id
            if await self._send_session_mention(bound_platform, session, message_chain):
                return None
            previous_id = self._platform_session_message_id(
                bound_platform,
                str(getattr(session, "session_id", "") or "").strip(),
            )
            result = await previous_sender(session, message_chain)
            self._schedule_platform_session_recall(
                bound_platform,
                session,
                previous_id,
                result,
            )
            return result

        send_by_session.__qqgroup_admin_owner__ = self
        send_by_session.__qqgroup_admin_previous__ = existing
        platform.send_by_session = send_by_session
        self._patched_platform_senders[platform] = existing

    async def _send_group_notice(
        self,
        client: Any,
        group_openid: str,
        text: str,
        *,
        member_openid: str = "",
        message_id: str = "",
        policy_auto_recall: bool = True,
    ) -> Any:
        """Send a moderation notice without exposing raw QQ mention markup."""

        text = self._without_qq_mentions(str(text or "")).strip()
        mention = self._mention(member_openid)
        if not mention:
            text = text.replace("{at_user}", "").strip()
            if not text:
                return None
            return await self._send_group_text(
                client,
                group_openid,
                text,
                message_id=message_id,
                policy_auto_recall=policy_auto_recall,
            )
        rendered = (
            text.replace("{at_user}", mention)
            if "{at_user}" in text
            else f"{mention} {text}".strip()
        )
        rendered = self._fit_notice_text(rendered, mention)
        return await self._send_mention_markdown(
            client,
            group_openid,
            rendered,
            message_id=message_id,
            policy_auto_recall=policy_auto_recall,
        )

    async def _send_mention_markdown(
        self, client: Any, group_openid: str, rendered: str, **options: Any
    ) -> Any:
        try:
            return await self._send_group_markdown(client, group_openid, rendered, **options)
        except OSError:
            # An ambiguous delivery must not trigger a second send.
            raise
        except Exception as exc:  # noqa: BLE001 - permission fallback
            self.logger.debug("带艾特提示发送失败，降级为普通文本：%s", exc)
            fallback = self._without_qq_mentions(rendered)
            fallback = re.sub(r"[ \t]{2,}", " ", fallback).strip()
            if not fallback:
                return None
            return await self._send_group_text(client, group_openid, fallback, **options)

    @staticmethod
    def _fit_notice_text(text: str, mention: str, limit: int = 1000) -> str:
        """Keep a complete first mention when the QQ text limit is reached."""

        value = str(text or "")
        if len(value) <= limit:
            return value
        if not mention or mention not in value or len(mention) >= limit:
            return value[:limit]
        before, after = value.split(mention, 1)
        available = limit - len(mention)
        before = before[:available]
        after = after[: max(0, available - len(before))]
        result = before + mention + after
        # Do not leave a second, partially copied mention at the boundary.
        last_open = result.rfind("<")
        tail = result[last_open:] if last_open >= 0 else ""
        if tail != mention and mention.startswith(tail):
            result = result[:last_open].rstrip()
        return result

    @staticmethod
    def _welcome_rule_groups(rule: dict[str, Any]) -> list[str]:
        value = rule.get("group_openids", rule.get("groups", []))
        if isinstance(value, (list, tuple, set)):
            return [str(item).strip() for item in value if str(item).strip()]
        return [item for item in re.split(r"[\s,，;；]+", str(value or "")) if item]

    def _welcome_rules_for_group(self, group_openid: str) -> list[tuple[int, dict[str, Any]]]:
        rules = normalize_welcome_rules(self.config.get(WELCOME_RULES_KEY, []))
        return [
            (index, rule)
            for index, rule in enumerate(rules)
            if rule.get("enabled", True)
            and (
                not self._welcome_rule_groups(rule)
                or group_openid in self._welcome_rule_groups(rule)
            )
        ]

    def _remember_welcome_request(
        self,
        group_openid: str,
        member_openid: str,
        request: dict[str, Any],
    ) -> None:
        """Retain a short-lived application for approvals outside the plugin."""

        if not group_openid or not member_openid or not self._welcome_rules_for_group(
            group_openid
        ):
            return
        now = time.monotonic()
        self._welcome_pending[(group_openid, member_openid)] = (
            now + WELCOME_PENDING_TTL,
            dict(request),
        )
        if len(self._welcome_pending) > WELCOME_PENDING_LIMIT:
            for key, (expires_at, _request) in tuple(self._welcome_pending.items()):
                if expires_at <= now:
                    self._welcome_pending.pop(key, None)
            while len(self._welcome_pending) > WELCOME_PENDING_LIMIT:
                self._welcome_pending.pop(next(iter(self._welcome_pending)))

    def _welcome_request_for_member(
        self,
        group_openid: str,
        member_openid: str,
    ) -> dict[str, Any] | None:
        key = (group_openid, member_openid)
        cached = self._welcome_pending.get(key)
        if cached is None:
            return None
        if cached[0] <= time.monotonic():
            self._welcome_pending.pop(key, None)
            return None
        return dict(cached[1])

    def _forget_welcome_request(self, group_openid: str, member_openid: str) -> None:
        self._welcome_pending.pop((group_openid, member_openid), None)

    @staticmethod
    def _welcome_render(
        template: str,
        *,
        group_name: str,
        group_openid: str,
        member_openid: str,
        username: str,
        uid: str,
        at_member: bool,
    ) -> str:
        user = username or member_openid
        values = {
            "at_user": "{at_user}" if at_member else "",
            "user": user,
            "username": username or user,
            "group_name": group_name or group_openid,
            "group_openid": group_openid,
            "member_openid": member_openid,
            "uid": uid,
        }
        text = str(template or "")
        for key, value in values.items():
            if key != "at_user":
                text = text.replace("{" + key + "}", str(value))
        return text.replace("{at_user}", "{at_user}" if at_member else "").strip()

    async def _send_welcome_messages(
        self,
        client: Any,
        group_openid: str,
        member_openid: str,
        *,
        username: str = "",
        group_name: str = "",
        request: dict[str, Any] | None = None,
    ) -> bool:
        rules = self._welcome_rules_for_group(group_openid)
        if not rules or self.management.match(group_openid, member_openid, str((request or {}).get("union_openid") or "")):
            return False
        pending_key = (group_openid, member_openid)
        if pending_key in self._welcome_inflight:
            return False
        self._welcome_inflight.add(pending_key)
        request = request or {}
        entry = self._group_config(group_openid) or {}
        group_name = str(
            group_name
            or entry.get("group_name")
            or request.get("group_name")
            or group_openid
        )
        username = str(username or request.get("username") or "").strip()
        uid = str(request.get("uid") or "").strip() or self._uid_for_member(
            group_openid, member_openid
        )
        now = time.monotonic()
        sent_any = False
        try:
            for index, rule in rules:
                sent_key = (group_openid, member_openid, index)
                if now - self._welcome_sent_at.get(sent_key, 0.0) < 30:
                    continue
                at_member = bool(
                    rule.get("at_member", "{at_user}" in str(rule.get("message") or ""))
                )
                text = self._welcome_render(
                    str(rule.get("message") or ""),
                    group_name=group_name,
                    group_openid=group_openid,
                    member_openid=member_openid,
                    username=username,
                    uid=uid,
                    at_member=at_member,
                )
                if not text:
                    continue
                try:
                    sent = await self._send_group_notice(
                        client,
                        group_openid,
                        text,
                        member_openid=member_openid if at_member else "",
                        policy_auto_recall=False,
                    )
                    if sent is None:
                        continue
                    self._welcome_sent_at[sent_key] = time.monotonic()
                    sent_any = True
                    try:
                        recall = int(rule.get("auto_recall_seconds") or 0)
                    except (TypeError, ValueError):
                        recall = 0
                    sent_id = str(
                        sent.get("id")
                        if isinstance(sent, dict)
                        else getattr(sent, "id", "") or ""
                    )
                    if recall and sent_id:
                        self._schedule_recall(
                            client,
                            group_openid,
                            sent_id,
                            min(120, max(0, recall)),
                            "welcome",
                        )
                except Exception as exc:  # noqa: BLE001 - welcome must not affect approval
                    self.logger.warning(
                        "发送入群欢迎消息失败：group=%s member=%s error=%s",
                        group_openid,
                        member_openid,
                        exc,
                    )
        finally:
            self._welcome_inflight.discard(pending_key)
        if sent_any:
            self._forget_welcome_request(group_openid, member_openid)
        return sent_any

    async def _send_pending_welcome(
        self,
        client: Any,
        group_openid: str,
        member_openid: str,
        *,
        username: str = "",
    ) -> bool:
        request = self._welcome_request_for_member(group_openid, member_openid)
        if request is None:
            return False
        return await self._send_welcome_messages(
            client,
            group_openid,
            member_openid,
            username=username,
            request=request,
        )

    def _welcome_candidate_entries(self) -> list[tuple[str, str]]:
        """Return bound groups whose welcome rules need an approval fallback."""

        entries = self.config.get("auto_review_groups") or []
        if not isinstance(entries, list):
            return []
        result: list[tuple[str, str]] = []
        seen: set[tuple[str, str]] = set()
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            group_openid = str(entry.get("group_openid") or "").strip()
            platform_id = str(entry.get("platform_id") or "").strip()
            key = (platform_id, group_openid)
            if not all(key) or key in seen or not self._welcome_rules_for_group(
                group_openid
            ):
                continue
            seen.add(key)
            result.append(key)
        return result

    async def _poll_welcome_group(
        self,
        client: Any,
        platform_id: str,
        group_openid: str,
    ) -> None:
        """Cache pending applications for groups using manual/native approval.

        QQ/AstrBot does not expose a member-joined event.  The pending list is
        therefore only a short-lived bridge; the actual welcome is sent when
        the approved member's first message arrives.
        """

        key = (platform_id, group_openid)
        cursor = self._welcome_poll_cursors.get(key, "")
        try:
            data = await QQGroupAPI(client).list_join_requests(
                group_openid,
                limit=50,
                cursor=cursor,
            )
        except (QQAPIError, AttributeError, TypeError, ValueError, RuntimeError) as exc:
            if cursor:
                self._welcome_poll_cursors.pop(key, None)
            now = time.monotonic()
            if now - self._welcome_poll_warning_at.get(key, 0.0) >= 600:
                self._welcome_poll_warning_at[key] = now
                self.logger.debug(
                    "欢迎补发无法读取入群申请：group=%s platform=%s error=%s",
                    group_openid,
                    platform_id,
                    exc,
                )
            return
        self._welcome_poll_cursors[key] = str(data.get("next_cursor") or "")
        for request in data.get("list") or []:
            if not isinstance(request, dict):
                continue
            member_openid = str(request.get("member_openid") or "").strip()
            if member_openid:
                self._remember_welcome_request(
                    group_openid,
                    member_openid,
                    request,
                )

    @staticmethod
    def _member_state_key(group_openid: str, member_openid: str) -> str:
        return f"{group_openid}:{member_openid}"

    @staticmethod
    def _request_identity(
        request: dict[str, Any],
        group_openid: str,
        member_openid: str,
    ) -> str:
        union_openid = str(request.get("union_openid") or "").strip()
        return (
            f"union:{union_openid}"
            if union_openid
            else f"member:{group_openid}:{member_openid}"
        )

    def _uid_binding_conflict(
        self,
        uid: str,
        identity: str,
    ) -> dict[str, Any] | None:
        binding = self._uid_bindings.get(uid)
        return binding if binding and binding.get("identity") != identity else None

    async def _bind_uid_identity(
        self,
        uid: str,
        request: dict[str, Any],
        group_openid: str,
        member_openid: str,
        *,
        group_name: str = "",
    ) -> None:
        identity = self._request_identity(request, group_openid, member_openid)
        current = self._uid_bindings.get(uid) or {}
        groups = list(dict.fromkeys([*(current.get("groups") or []), group_openid]))
        members = dict(current.get("members") or {})
        members[group_openid] = member_openid
        raw_group_names = current.get("group_names_by_id")
        group_names_by_id = (
            {
                str(key): str(value).strip()[:160]
                for key, value in raw_group_names.items()
                if str(key).strip() and str(value).strip()
            }
            if isinstance(raw_group_names, dict)
            else {}
        )
        resolved_group_name = str(group_name or "").strip()
        if not resolved_group_name:
            entry = self._group_config(group_openid)
            resolved_group_name = str((entry or {}).get("group_name") or "").strip()
        if resolved_group_name:
            group_names_by_id[group_openid] = resolved_group_name[:160]
        self._uid_bindings[uid] = {
            "uid": uid,
            "identity": identity,
            "union_openid": str(request.get("union_openid") or ""),
            "member_openid": member_openid,
            "members": members,
            "username": str(request.get("username") or ""),
            "groups": groups,
            "group_names_by_id": group_names_by_id,
            "bound_at": current.get("bound_at") or int(time.time()),
            "last_seen_at": int(time.time()),
        }
        self._index_uid_binding(uid, self._uid_bindings[uid])
        self._trim_uid_bindings()
        await self._save_state()

    def _uid_for_member(self, group_openid: str, member_openid: str) -> str:
        if (
            self._uid_binding_index_source is not self._uid_bindings
            or self._uid_binding_index_size != len(self._uid_bindings)
        ):
            self._rebuild_uid_binding_index()
        key = (str(group_openid or ""), str(member_openid or ""))
        uid = self._uid_binding_members.get(key, "")
        if uid and uid in self._uid_bindings:
            binding = self._uid_bindings.get(uid)
            if key in dict(self._binding_member_pairs(uid, binding)):
                return uid
            self._rebuild_uid_binding_index()
            return self._uid_binding_members.get(key, "")
        # Legacy integrations may mutate a nested binding without changing the
        # outer dictionary size. Rebuild only after a miss; normal lookups stay
        # O(1) while compatibility writes remain discoverable.
        self._rebuild_uid_binding_index()
        return self._uid_binding_members.get(key, "")

    async def _record_uid_violation(
        self,
        uid: str,
        group_openid: str,
        member_openid: str,
        reason: str,
        *,
        content: str = "",
        message_id: str = "",
        action_member_openid: str = "",
        request: dict[str, Any] | None = None,
        action: str = "recall",
        ai_review: dict[str, Any] | None = None,
    ) -> None:
        binding = self._uid_bindings.get(uid)
        now = int(time.time())
        if binding and action != "record_only":
            binding["violation_count"] = int(binding.get("violation_count") or 0) + 1
            binding["last_violation_at"] = now
            binding["last_violation_group"] = group_openid
            binding["last_violation_member"] = member_openid
            binding["last_violation_reason"] = reason[:200]
            binding["last_violation_content"] = content[:1_000]
        request = request or {}
        entry = self._group_config(group_openid)
        existing_record_ids = {
            str(record.get("record_id") or "")
            for record in self._violation_records
            if isinstance(record, dict)
        }
        record_id = secrets.token_urlsafe(12)
        while record_id in existing_record_ids:
            record_id = secrets.token_urlsafe(12)
        self._violation_records.append(
            {
                "uid": uid,
                "username": str(
                    request.get("username")
                    or (binding or {}).get("username")
                    or ""
                )[:120],
                "identity": (binding or {}).get("identity", ""),
                "union_openid": str(
                    request.get("union_openid")
                    or (binding or {}).get("union_openid")
                    or ""
                )[:128],
                "member_openid": member_openid[:128],
                "action_member_openid": action_member_openid[:128],
                "group_openid": group_openid[:128],
                "group_name": str((entry or {}).get("group_name") or "")[:160],
                "created_at": now,
                "record_id": record_id,
                "review_status": "pending",
                "reviewed_at": 0,
                "reason": reason[:200],
                "rule": reason[:200],
                "content": content[:1_000],
                "message_id": message_id[:256],
                "action": action[:32],
                "ai_provider": str((ai_review or {}).get("provider") or "")[:128],
                "ai_decision": str((ai_review or {}).get("decision") or "")[:16],
                "ai_confidence": (ai_review or {}).get("confidence"),
                "ai_reason": str((ai_review or {}).get("reason") or "")[:200],
                "ai_confirm_provider": str(
                    (ai_review or {}).get("confirm_provider") or ""
                )[:128],
                "ai_confirm_decision": str(
                    (ai_review or {}).get("confirm_decision") or ""
                )[:16],
                "ai_confirm_confidence": (ai_review or {}).get(
                    "confirm_confidence"
                ),
                "ai_confirm_reason": str(
                    (ai_review or {}).get("confirm_reason") or ""
                )[:200],
            }
        )
        self._violation_records = self._violation_records[-2_000:]
        self._violation_state_dirty = True
        now_monotonic = time.monotonic()
        if binding or now_monotonic - self._last_violation_state_save_at >= 5:
            await self._save_state()
            self._last_violation_state_save_at = now_monotonic
        else:
            self._schedule_violation_state_flush()

    async def _mark_suspicious(
        self,
        request: dict[str, Any],
        group_openid: str,
        member_openid: str,
        reason: str,
        *,
        uid: str = "",
        group_name: str = "",
    ) -> None:
        key = self._member_state_key(group_openid, member_openid)
        verified_uid = str(
            uid
            or request.get("uid")
            or self._uid_for_member(group_openid, member_openid)
            or ""
        ).strip()
        resolved_group_name = str(group_name or "").strip()
        if not resolved_group_name:
            entry = self._group_config(group_openid)
            resolved_group_name = str((entry or {}).get("group_name") or "").strip()
        record = {
            "group_openid": group_openid,
            "member_openid": member_openid,
            "union_openid": str(request.get("union_openid") or ""),
            "username": str(request.get("username") or ""),
            "reason": reason,
            "created_at": int(time.time()),
        }
        if resolved_group_name:
            record["group_name"] = resolved_group_name[:160]
        if verified_uid:
            record["uid"] = verified_uid
            record["bilibili_uid"] = verified_uid
        self._suspicious_members[key] = record
        self._trim_suspicious_members()
        await self._save_state()

    async def _clear_suspicious(
        self,
        group_openid: str,
        member_openid: str,
    ) -> None:
        key = self._member_state_key(group_openid, member_openid)
        if self._suspicious_members.pop(key, None) is not None:
            await self._save_state()

    async def _send_verification_challenge(
        self,
        client: Any,
        group_openid: str,
        member_openid: str,
        *,
        message_id: str = "",
    ) -> None:
        async with self._verification_send_lock:
            self._cleanup_tokens()
            if any(
                data[0] > time.monotonic()
                and len(data) >= 3
                and data[1:3] == (group_openid, member_openid)
                for data in self._verification_tokens.values()
            ):
                return
            await self._send_verification_challenge_once(
                client,
                group_openid,
                member_openid,
                message_id=message_id,
            )

    async def _send_verification_challenge_once(
        self,
        client: Any,
        group_openid: str,
        member_openid: str,
        *,
        message_id: str = "",
    ) -> None:
        left = 2 + secrets.randbelow(8)
        right = 2 + secrets.randbelow(8)
        answer = left + right
        options = [answer, answer - 2, answer - 1, answer + 1]
        secrets.SystemRandom().shuffle(options)
        recall_enabled, timeout_seconds = self._verification_policy(group_openid)
        token = self._verification_token(
            group_openid,
            member_openid,
            answer,
            ttl_seconds=timeout_seconds,
            recall_enabled=recall_enabled,
        )
        buttons = []
        for index, value in enumerate(options):
            buttons.append(
                {
                    "id": f"verify-{index}",
                    "render_data": {
                        "label": str(value),
                        "visited_label": str(value),
                        "style": 1,
                    },
                    "action": {
                        "type": 1,
                        "permission": {
                            "type": 0,
                            "specify_user_ids": [member_openid],
                        },
                        "data": f"qqgv:{token}:{value}",
                        "unsupport_tips": "请升级 QQ 后完成真人验证",
                    },
                }
            )
        # Some QQ clients render only one line of a keyboard card. Keep every
        # essential instruction on that line. A text message is sent only when
        # the keyboard request fails, avoiding two visible prompts.
        card_prompt = (
            f"算式：{left} + {right} = ?；"
            "真人验证：这是入群安全验证。请点击下方正确答案按钮；"
            "如果看不到按钮，请直接发送正确数字；未完成验证前发送的消息会被撤回。"
        )
        prompt = (
            "真人验证提示：这是入群安全验证，请完成后恢复发言。"
            f"算式：{left} + {right} = ?；"
            "请点击下方正确答案按钮；如果看不到按钮，请直接发送正确数字；"
            "未完成验证前发送的消息会被撤回。"
        )
        # Do not reuse the triggering message id: QQ treats it as an
        # idempotency/reply key on some clients and silently drops the prompt.
        card_seq = self._next_outbound_message_seq()
        sent_ids: list[str] = []
        try:
            sent = await self._send_group_markdown(
                client,
                group_openid,
                card_prompt,
                keyboard={"content": {"rows": [{"buttons": buttons}]}},
                msg_seq=card_seq,
                policy_auto_recall=False,
            )
            message_id_value = (
                sent.get("id")
                if isinstance(sent, dict)
                else getattr(sent, "id", "")
            )
            if message_id_value:
                sent_ids.append(str(message_id_value))
        except Exception as card_exc:  # noqa: BLE001 - Markdown/keyboard boundary
            # A transport timeout/reset is ambiguous: QQ may have accepted the
            # card before the client raised. Sending a second message here is
            # exactly what produces the duplicated card + text seen in QQ.
            if not self._verification_card_failure_is_definitive(card_exc):
                self.logger.warning(
                    "真人验证按钮卡发送结果不确定，跳过文字兜底以避免重复：%s",
                    self._plain_text(card_exc, 200),
                )
                return
            self.logger.debug("真人验证按钮卡被明确拒绝，将发送文字提示：%s", card_exc)
            try:
                sent = await self._send_group_text(
                    client,
                    group_openid,
                    prompt,
                    msg_seq=self._next_outbound_message_seq(),
                    policy_auto_recall=False,
                )
                message_id_value = (
                    sent.get("id")
                    if isinstance(sent, dict)
                    else getattr(sent, "id", "")
                )
                if message_id_value:
                    sent_ids.append(str(message_id_value))
            except Exception:
                self._verification_tokens.pop(token, None)
                raise
        if not sent_ids:
            self._verification_tokens.pop(token, None)
            raise RuntimeError("真人验证消息发送失败")
        data = self._verification_tokens.get(token)
        if data is not None:
            self._verification_tokens[token] = (
                *data[:4],
                tuple(sent_ids),
                recall_enabled,
            )
            if recall_enabled:
                self._schedule_verification_recall(
                    client,
                    token,
                    group_openid,
                    tuple(sent_ids),
                    timeout_seconds,
                )

    @staticmethod
    def _verification_card_failure_is_definitive(exc: BaseException) -> bool:
        """Return whether a button-card error proves the request was rejected."""

        status = getattr(exc, "status", None)
        if status is None:
            status = getattr(exc, "status_code", None)
        try:
            if 400 <= int(status) < 500:
                return True
        except (TypeError, ValueError):
            pass
        detail = str(exc or "").casefold()
        if not detail:
            return False
        # These errors are generated before delivery by QQ/botpy. Unknown
        # transport errors remain ambiguous and must not trigger a second send.
        return any(
            marker in detail
            for marker in (
                "keyboard",
                "markdown",
                "permission",
                "权限",
                "按钮",
                "不支持",
                "unsupported",
                "invalid argument",
                "invalid parameter",
                "参数",
            )
        )

    @staticmethod
    def _verification_message_ids(data: tuple[Any, ...]) -> tuple[str, ...]:
        if len(data) < 5 or not isinstance(data[4], (list, tuple)):
            return ()
        return tuple(str(item) for item in data[4] if str(item or "").strip())

    @staticmethod
    def _verification_recall_enabled(data: tuple[Any, ...]) -> bool:
        return bool(data[5]) if len(data) > 5 else True

    def _cancel_verification_recall(self, token: str) -> None:
        task = self._verification_recall_tasks.pop(token, None)
        if task is not None and not task.done():
            task.cancel()

    def _schedule_verification_recall(
        self,
        client: Any,
        token: str,
        group_openid: str,
        message_ids: tuple[str, ...],
        timeout_seconds: int,
    ) -> None:
        task = asyncio.create_task(
            self._recall_verification_after_timeout(
                client,
                token,
                group_openid,
                message_ids,
                timeout_seconds,
            ),
            name="qqgroup-admin-verification-recall",
        )
        self._verification_recall_tasks[token] = task
        self._recall_tasks.add(task)

        def done(completed: asyncio.Task[None]) -> None:
            self._recall_tasks.discard(completed)
            if self._verification_recall_tasks.get(token) is completed:
                self._verification_recall_tasks.pop(token, None)

        task.add_done_callback(done)

    async def _recall_verification_after_timeout(
        self,
        client: Any,
        token: str,
        group_openid: str,
        message_ids: tuple[str, ...],
        timeout_seconds: int,
    ) -> None:
        await asyncio.sleep(timeout_seconds)
        await self._recall_messages(QQGroupAPI(client), group_openid, list(message_ids))
        data = self._verification_tokens.get(token)
        if data is not None and self._verification_message_ids(data) == message_ids:
            self._verification_tokens.pop(token, None)

    async def _finish_verification(
        self,
        client: Any,
        token: str,
        data: tuple[Any, ...],
    ) -> None:
        self._verification_tokens.pop(token, None)
        self._cancel_verification_recall(token)
        if self._verification_recall_enabled(data):
            message_ids = self._verification_message_ids(data)
            if message_ids:
                await self._recall_messages(
                    QQGroupAPI(client), str(data[1]), list(message_ids)
                )

    async def _consume_verification_answer(
        self,
        client: Any,
        group_openid: str,
        member_openid: str,
        text: str,
    ) -> bool:
        # 只接受纯数字，避免把普通带前缀文本误当作验证答案。
        match = re.fullmatch(r"\s*(\d{1,6})\s*", str(text or ""))
        if not match:
            return False
        self._cleanup_tokens()
        token_data = next(
            (
                (token, data)
                for token, data in self._verification_tokens.items()
                if data[0] > time.monotonic()
                and data[1:3] == (group_openid, member_openid)
            ),
            None,
        )
        if token_data is None or int(match.group(1)) != token_data[1][3]:
            return False
        await self._finish_verification(client, token_data[0], token_data[1])
        await self._clear_suspicious(group_openid, member_openid)
        await self._send_group_notice(
            client,
            group_openid,
            "真人验证已通过，可以正常发言。",
            member_openid=member_openid,
        )
        return True

    def _qq_platforms(self) -> list[Any]:
        manager = getattr(self.context, "platform_manager", None)
        return [
            platform
            for platform in (manager.get_insts() if manager else [])
            if platform.meta().name in QQ_PLATFORM_NAMES
        ]

    def _patch_qq_clients(self) -> None:
        for platform in self._qq_platforms():
            try:
                self._patch_qq_platform_sender(platform)
                client = platform.get_client()
                self._patch_qq_connect_intents(client)
                existing = getattr(client, "on_interaction_create", None)
                owner = getattr(existing, "__qqgroup_admin_owner__", None)
                if owner is self:
                    # The interaction wrapper is already ours.  Keep it
                    # intact, but continue below so a missing member wrapper
                    # can be restored after a client reconnect or reload.
                    self._patched_clients.setdefault(
                        client,
                        getattr(
                            existing,
                            "__qqgroup_admin_previous__",
                            None,
                        ),
                    )
                else:
                    if owner is not None:
                        existing = getattr(
                            existing,
                            "__qqgroup_admin_previous__",
                            existing,
                        )
                    if hasattr(client, "intents"):
                        client.intents |= INTERACTION_INTENT

                    async def interaction_handler(
                        interaction: Any,
                        bound_client: Any = client,
                        previous_handler: Any = existing,
                    ) -> None:
                        handled = await self._handle_interaction(
                            bound_client,
                            interaction,
                        )
                        if not handled and previous_handler is not None:
                            await previous_handler(interaction)

                    interaction_handler.__qqgroup_admin_owner__ = self
                    interaction_handler.__qqgroup_admin_previous__ = existing
                    client.on_interaction_create = interaction_handler
                    self._patched_clients[client] = existing
                if self._install_group_member_event(client):
                    previous_member = getattr(client, "on_group_member_add", None)
                    owner = getattr(
                        previous_member,
                        "__qqgroup_admin_owner__",
                        None,
                    )
                    if owner is not self:
                        if owner is not None:
                            previous_member = getattr(
                                previous_member,
                                "__qqgroup_admin_previous__",
                                previous_member,
                            )

                        async def group_member_handler(
                            member_event: Any,
                            bound_client: Any = client,
                            previous_handler: Any = previous_member,
                        ) -> None:
                            group_openid = str(
                                getattr(member_event, "group_openid", "") or ""
                            ).strip()
                            member_openid = str(
                                getattr(member_event, "member_openid", "") or ""
                            ).strip()
                            if group_openid and member_openid:
                                try:
                                    request = (
                                        self._welcome_request_for_member(
                                            group_openid,
                                            member_openid,
                                        )
                                        or {}
                                    )
                                    request.update(
                                        {
                                            "member_openid": member_openid,
                                            "user_openid": str(
                                                getattr(
                                                    member_event,
                                                    "user_openid",
                                                    "",
                                                )
                                                or ""
                                            ),
                                        }
                                    )
                                    await self._send_welcome_messages(
                                        bound_client,
                                        group_openid,
                                        member_openid,
                                        request=request,
                                    )
                                except Exception as exc:  # noqa: BLE001 - welcome is best effort
                                    self.logger.warning(
                                        "群成员加入事件发送欢迎失败：group=%s member=%s error=%s",
                                        group_openid,
                                        member_openid,
                                        exc,
                                    )
                            if previous_handler is not None:
                                await previous_handler(member_event)

                        group_member_handler.__qqgroup_admin_owner__ = self
                        group_member_handler.__qqgroup_admin_previous__ = previous_member
                        client.on_group_member_add = group_member_handler
                        self._patched_member_clients[client] = previous_member
            except Exception as exc:  # noqa: BLE001 - private botpy boundary
                self.logger.warning("安装 QQ 群管理按钮回调失败：%s", exc)

    @staticmethod
    def _ensure_qq_session_intents(session: Any) -> None:
        if not isinstance(session, dict):
            return
        try:
            session["intent"] = int(session.get("intent") or 0) | (
                INTERACTION_INTENT | GROUP_MEMBER_INTENT
            )
        except (TypeError, ValueError):
            return

    def _patch_qq_connect_intents(self, client: Any) -> None:
        """Keep custom intents in botpy's per-connection session snapshot."""

        if hasattr(client, "intents"):
            try:
                client.intents = int(client.intents) | (
                    INTERACTION_INTENT | GROUP_MEMBER_INTENT
                )
            except (TypeError, ValueError):
                pass

        previous = getattr(client, "bot_connect", None)
        owner = getattr(previous, "__qqgroup_admin_owner__", None)
        if callable(previous) and owner is not self:
            if owner is not None:
                previous = getattr(previous, "__qqgroup_admin_previous__", previous)

            async def bot_connect(
                session: Any,
                previous_connect: Any = previous,
            ) -> Any:
                self._ensure_qq_session_intents(session)
                return await previous_connect(session)

            bot_connect.__qqgroup_admin_owner__ = self
            bot_connect.__qqgroup_admin_previous__ = previous
            client.bot_connect = bot_connect
            self._patched_connect_clients[client] = previous
        elif owner is self:
            self._patched_connect_clients.setdefault(
                client,
                getattr(previous, "__qqgroup_admin_previous__", None),
            )

        connection = getattr(client, "_connection", None)
        previous_connection = getattr(connection, "_connect", None)
        connection_owner = getattr(
            previous_connection,
            "__qqgroup_admin_owner__",
            None,
        )
        if connection is not None and callable(previous_connection):
            if connection_owner is self:
                self._patched_connection_connects.setdefault(
                    connection,
                    getattr(
                        previous_connection,
                        "__qqgroup_admin_previous__",
                        None,
                    ),
                )
            else:
                if connection_owner is not None:
                    previous_connection = getattr(
                        previous_connection,
                        "__qqgroup_admin_previous__",
                        previous_connection,
                    )

                async def connection_connect(
                    session: Any,
                    previous_connect: Any = previous_connection,
                ) -> Any:
                    self._ensure_qq_session_intents(session)
                    return await previous_connect(session)

                connection_connect.__qqgroup_admin_owner__ = self
                connection_connect.__qqgroup_admin_previous__ = previous_connection
                connection._connect = connection_connect
                self._patched_connection_connects[connection] = previous_connection

        for session in getattr(connection, "_session_list", ()) or ():
            self._ensure_qq_session_intents(session)

    def _install_group_member_event(self, client: Any) -> bool:
        """Bridge QQ's GROUP_MEMBER_ADD event missing from qq-botpy 1.2.1."""

        try:
            from botpy.connection import ConnectionState
        except (ImportError, ModuleNotFoundError):
            return False

        if not hasattr(ConnectionState, "parse_group_member_add"):
            def parse_group_member_add(state: Any, payload: Any) -> None:
                payload = payload if isinstance(payload, dict) else {}
                data = payload.get("d")
                data = data if isinstance(data, dict) else {}
                state._dispatch(
                    "group_member_add",
                    SimpleNamespace(
                        event_id=payload.get("id"),
                        timestamp=data.get("timestamp"),
                        group_openid=data.get("group_openid"),
                        member_openid=data.get("member_openid"),
                        user_openid=data.get("user_openid"),
                    ),
                )

            setattr(ConnectionState, "parse_group_member_add", parse_group_member_add)

        connection = getattr(client, "_connection", None)
        state = getattr(connection, "state", None)
        parser = getattr(state, "parse_group_member_add", None)
        if state is not None and isinstance(getattr(state, "parsers", None), dict):
            if parser is not None:
                state.parsers.setdefault("group_member_add", parser)
        if hasattr(client, "intents"):
            client.intents |= GROUP_MEMBER_INTENT
        return True

    def _cleanup_tokens(self) -> None:
        now = time.monotonic()
        self._approval_tokens = {
            token: data
            for token, data in self._approval_tokens.items()
            if data[0] > now
        }
        self._approval_contexts = {
            token: request
            for token, request in self._approval_contexts.items()
            if token in self._approval_tokens
        }
        self._settings_tokens = {
            token: data
            for token, data in self._settings_tokens.items()
            if data[0] > now
        }
        self._verification_tokens = {
            token: data
            for token, data in self._verification_tokens.items()
            if data[0] > now
        }

    def _approval_token(
        self,
        group_openid: str,
        member_openid: str,
        join_request_id: str,
        *,
        request: dict[str, Any] | None = None,
    ) -> str:
        self._cleanup_tokens()
        token = secrets.token_urlsafe(12)
        self._approval_tokens[token] = (
            time.monotonic() + BUTTON_TOKEN_TTL,
            group_openid,
            member_openid,
            join_request_id,
        )
        if request:
            self._approval_contexts[token] = dict(request)
        return token

    def _settings_token(
        self,
        group_openid: str,
        platform_id: str,
        group_name: str,
    ) -> str:
        self._cleanup_tokens()
        token = secrets.token_urlsafe(12)
        self._settings_tokens[token] = (
            time.monotonic() + BUTTON_TOKEN_TTL,
            group_openid,
            platform_id,
            group_name,
        )
        return token

    def _verification_token(
        self,
        group_openid: str,
        member_openid: str,
        answer: int,
        *,
        ttl_seconds: int = VERIFICATION_TOKEN_TTL,
        recall_enabled: bool = True,
    ) -> str:
        self._cleanup_tokens()
        for old_token, data in tuple(self._verification_tokens.items()):
            if len(data) >= 3 and data[1:3] == (group_openid, member_openid):
                self._verification_tokens.pop(old_token, None)
                self._cancel_verification_recall(old_token)
        token = secrets.token_urlsafe(12)
        self._verification_tokens[token] = (
            time.monotonic()
            + self._bounded_int(ttl_seconds, VERIFICATION_TOKEN_TTL, 15, 600),
            group_openid,
            member_openid,
            answer,
            (),
            bool(recall_enabled),
        )
        return token

    def _forget_request_tokens(
        self,
        group_openid: str,
        join_request_id: str,
    ) -> None:
        self._approval_tokens = {
            token: data
            for token, data in self._approval_tokens.items()
            if data[1] != group_openid or data[3] != join_request_id
        }
        self._approval_contexts = {
            token: request
            for token, request in self._approval_contexts.items()
            if token in self._approval_tokens
        }

    async def _approve_request(
        self,
        api: QQGroupAPI,
        group_openid: str,
        member_openid: str,
        join_request_id: str,
        *,
        op: str,
        reject_reason: str = "",
        token: str = "",
    ) -> None:
        # ponytail: one global pacer is enough at QQ's 60 QPM approval ceiling.
        async with self._approval_lock:
            wait = 1.05 - (time.monotonic() - self._last_approval_at)
            if wait > 0:
                await asyncio.sleep(wait)
            if token:
                approval = self._approval_tokens.get(token)
                if (not approval or approval[0] <= time.monotonic()
                        or approval[1:] != (group_openid, member_openid, join_request_id)):
                    raise ValueError("入群申请已处理或过期，请刷新")
            try:
                await api.approve_join_request(
                    group_openid,
                    member_openid,
                    op=op,
                    join_request_id=join_request_id,
                    reject_reason=reject_reason,
                )
            finally:
                self._last_approval_at = time.monotonic()
        self._forget_request_tokens(group_openid, join_request_id)

    async def _handle_interaction(self, client: Any, interaction: Any) -> bool:
        interaction_id = str(getattr(interaction, "id", "") or "")
        data = getattr(interaction, "data", None)
        resolved = getattr(data, "resolved", None)
        button_data = str(getattr(resolved, "button_data", "") or "")
        parts = button_data.split(":")
        group_openid = str(getattr(interaction, "group_openid", "") or "")
        prefix = parts[0] if parts else ""
        valid_action = (
            parts[2] in {"approve", "decline"}
            if prefix == "qqga" and len(parts) == 3
            else parts[2] in SETTINGS_ACTIONS
            if prefix == "qqgs" and len(parts) == 3
            else parts[2].isdigit()
            if prefix == "qqgv" and len(parts) == 3
            else False
        )
        if (
            getattr(interaction, "type", None) != 11
            or getattr(interaction, "chat_type", None) != 1
            or not interaction_id
            or not group_openid
            or len(parts) != 3
            or prefix not in {"qqga", "qqgs", "qqgv"}
            or not valid_action
        ):
            return False

        self._cleanup_tokens()
        clicker = str(getattr(interaction, "group_member_openid", "") or "")
        token_data = (
            self._approval_tokens.get(parts[1])
            if prefix == "qqga"
            else self._settings_tokens.get(parts[1])
            if prefix == "qqgs"
            else self._verification_tokens.get(parts[1])
        )
        response_code = 3 if token_data is None else 0
        if token_data is not None and (
            token_data[1] != group_openid
            or (prefix == "qqgv" and token_data[2] != clicker)
        ):
            response_code = 4
        try:
            await client.api.on_interaction_result(interaction_id, response_code)
        except Exception as exc:  # noqa: BLE001 - botpy raises transport errors
            self.logger.warning("回应 QQ 按钮互动事件失败：%s", exc)
        if response_code:
            return True

        try:
            if prefix == "qqga":
                _, _, member_openid, join_request_id = token_data
                approval_context = self._approval_contexts.get(parts[1])
                entry = self._group_config(group_openid)
                reason = str((entry or {}).get("button_reject_reason") or "管理员拒绝")
                await self._approve_request(
                    QQGroupAPI(client),
                    group_openid,
                    member_openid,
                    join_request_id,
                    op=parts[2],
                    token=parts[1],
                    reject_reason=reason if parts[2] == "decline" else "",
                )
                if parts[2] == "approve":
                    await self._send_welcome_messages(
                        client,
                        group_openid,
                        member_openid,
                        request=approval_context,
                    )
            elif prefix == "qqgs":
                panel = {
                    "home": self._send_settings_home,
                    "conditions": self._send_condition_settings,
                    "moderation": self._send_moderation_settings,
                    "keywords": self._send_keyword_settings,
                    "bilibili": self._send_bilibili_settings,
                }.get(parts[2])
                if panel is not None:
                    await panel(
                        client,
                        group_openid,
                        parts[1],
                        token_data[3],
                    )
                else:
                    await self._apply_settings_button(
                        client,
                        group_openid,
                        token_data[2],
                        parts[2],
                        token_data[3],
                    )
            else:
                if int(parts[2]) != token_data[3]:
                    self._verification_tokens.pop(parts[1], None)
                    self._cancel_verification_recall(parts[1])
                    await self._send_verification_challenge(
                        client,
                        group_openid,
                        clicker,
                    )
                else:
                    await self._finish_verification(client, parts[1], token_data)
                    await self._clear_suspicious(group_openid, clicker)
                    await self._send_group_notice(
                        client,
                        group_openid,
                        "真人验证已通过，可以正常发言。",
                        member_openid=clicker,
                    )
        except QQAPIError as exc:
            self.logger.warning("处理 QQ 群管理按钮失败：%s", exc)
            with suppress(Exception):
                await self._send_group_text(
                    client,
                    group_openid,
                    f"按钮操作失败：{self._plain_text(exc, 200)}",
                )
        except (AttributeError, TypeError, ValueError, RuntimeError) as exc:
            self.logger.warning("处理 QQ 群管理按钮失败：%s", exc)
            with suppress(Exception):
                await self._send_group_text(
                    client,
                    group_openid,
                    f"按钮操作失败：{self._plain_text(exc, 200)}",
                )
        return True

    def _target_member(self, event: AstrMessageEvent, value: str) -> str:
        raw, group, _ = self._context(event)
        if not value.startswith(("@", "<@")):
            return parse_openids(value, max_items=1)[0]

        targets = []
        mentions = self._raw_data(event).get("mentions") or getattr(raw, "mentions", None)
        for mention in mentions or []:
            if isinstance(mention, dict):
                mention = SimpleNamespace(**mention)
            member_openid = getattr(mention, "member_openid", None)
            if getattr(mention, "scope", "") == "all" or member_openid == "all":
                raise ValueError("不能将全体成员作为单个成员操作")
            is_bot = getattr(mention, "is_you", False) or getattr(mention, "bot", False)
            if member_openid and not is_bot:
                self.management.observe(group, str(member_openid), {
                    key: getattr(mention, key, None)
                    for key in ("username", "member_nickname", "member_role", "union_openid")
                })
                targets.append(str(member_openid))
        targets = list(dict.fromkeys(targets))
        if len(targets) != 1:
            raise ValueError("使用 @成员 时，消息中必须恰好提及一名非机器人用户")
        return targets[0]

    @staticmethod
    def _recall_count(value: str) -> int:
        value = str(value or "").strip()
        if not value.isdigit():
            raise ValueError("撤回数量必须是整数")
        count = int(value)
        if not 1 <= count <= RECENT_RECALL_LIMIT:
            raise ValueError(f"每次最多撤回 {RECENT_RECALL_LIMIT} 条消息")
        return count

    @staticmethod
    def _value(value: Any) -> str:
        return str(value) if value not in {None, ""} else "-"

    @staticmethod
    def _list(value: Any) -> str:
        return ", ".join(str(item) for item in (value or [])) or "-"

    @staticmethod
    def _strategy_id(strategy: dict[str, Any]) -> str:
        strategy_id = str(strategy.get("strategy_id") or "")
        if not strategy_id:
            raise RuntimeError("QQ API 未返回自动审核策略 ID")
        return strategy_id

    def _group_config(
        self,
        group_openid: str,
        *,
        required: bool = False,
    ) -> dict[str, Any] | None:
        entries = self.config.get("auto_review_groups") or []
        if not isinstance(entries, list):
            raise TypeError("WebUI 自动审核配置格式错误")
        matches = [
            entry
            for entry in entries
            if isinstance(entry, dict)
            and str(entry.get("group_openid") or "").strip() == group_openid
        ]
        if len(matches) > 1:
            raise ValueError("WebUI 中当前群存在重复的自动审核配置")
        if required and not matches:
            raise ValueError("当前群尚未绑定，请发送 /审核设置 并点击绑定")
        return matches[0] if matches else None

    async def _bind_group(
        self,
        client: Any,
        group_openid: str,
        platform_id: str,
        group_name: str = "",
    ) -> dict[str, Any]:
        if not group_name:
            data = await QQGroupAPI(client).get_group_info(group_openid)
            group_name = str(data.get("group_name") or "").strip()
        if not group_name:
            raise RuntimeError("QQ API 未返回群名称，无法完成绑定")
        if any(ord(char) < 32 for char in group_name):
            raise ValueError("群名称包含非法控制字符")

        entry = self._group_config(group_openid)
        if entry is None:
            entries = self.config.get("auto_review_groups") or []
            if not isinstance(entries, list):
                raise TypeError("WebUI 自动审核配置格式错误")
            entry = {
                "__template_key": GROUP_TEMPLATE_KEY,
                "group_name": group_name,
                "group_openid": group_openid,
                "enabled": False,
                "whitelist_qq_numbers": "",
                "scan_pending": True,
                "uid_review_enabled": False,
                "uid_check_enabled": True,
                "uid_exists_auto_approve": False,
                "approve_keywords": "",
                "reject_keywords": "",
                "condition_logic": "all",
                "fallback_action": "pending",
                "fallback_human_verify_enabled": False,
                "button_reject_reason": "管理员拒绝",
                "moderation_enabled": False,
                "moderation_exempt_admins": True,
                "member_blacklist": "",
                "member_whitelist": "",
                "blacklist_reply": "成员命中本群黑名单，消息已撤回。",
                "blacklist_at_member": True,
                "message_reject_keywords": "",
                "message_reject_reply": "消息命中本群禁止关键词，已撤回。",
                "message_reject_at_member": True,
                "image_keyword_review_enabled": False,
                "image_reject_keywords": "",
                "image_reject_reply": "图片文字命中本群禁止关键词，已撤回。",
                "image_reject_at_member": True,
                "image_spam_enabled": False,
                "image_spam_count": 5,
                "image_spam_window_seconds": 15,
                "image_spam_group_min_members": 2,
                "image_spam_recall_count": 5,
                "image_spam_reply": "检测到连续发送图片或表情，相关消息已撤回。",
                "image_spam_at_member": True,
                "repeat_review_enabled": False,
                "repeat_count": 4,
                "repeat_window_seconds": 30,
                "repeat_mute_min_seconds": 60,
                "repeat_mute_max_seconds": 600,
                "repeat_reply": "检测到集中复读，已随机禁言一名参与者。",
                "repeat_at_member": True,
                "bilibili_uids": "",
                "bilibili_dynamic_enabled": False,
                "bilibili_live_enabled": False,
                "keyword_replies": [],
                "platform_id": platform_id,
                "managed_strategy_id": "",
                "applied_whitelist": "",
            }
            entries.append(entry)
            self.config["auto_review_groups"] = entries
        else:
            entry["group_name"] = group_name
            entry["platform_id"] = platform_id
        self._save_config()
        return entry

    @staticmethod
    def _policy_group_openids(policy: dict[str, Any]) -> list[str]:
        value = policy.get("group_openids", [])
        if isinstance(value, str):
            value = re.split(r"[\s,，;；]+", value.strip())
        if not isinstance(value, list):
            return []
        return list(
            dict.fromkeys(str(item or "").strip() for item in value if str(item or "").strip())
        )

    def _configured_global_policies(self) -> list[dict[str, Any]]:
        value = self.config.get(GLOBAL_POLICIES_KEY)
        if not isinstance(value, list):
            return []
        return [item for item in value if isinstance(item, dict)]

    def _legacy_global_policy(self) -> dict[str, Any]:
        policy = {
            "name": "默认全局策略",
            "enabled": True,
            "group_openids": [],
        }
        # Keep absent keys absent so the moderation layer can preserve legacy
        # per-group image/repeat settings until the user explicitly saves a
        # new scoped policy in WebUI.
        for key in GLOBAL_POLICY_DEFAULTS:
            if key not in self.config:
                continue
            value = self.config.get(key)
            policy[key] = list(value) if isinstance(value, list) else value
        return policy

    def _global_ai_policy(self) -> dict[str, Any]:
        """Return the single top-level AI/OCR policy used by every group."""
        legacy = self._legacy_global_policy()
        return {
            key: (
                list(legacy[key]) if isinstance(legacy.get(key), list) else legacy.get(key)
            )
            for key in GLOBAL_AI_POLICY_KEYS
            if key in legacy
        }

    def _global_ai_values_for_web(self) -> dict[str, Any]:
        """Expose AI/OCR settings independently from scoped policy profiles."""
        configured = self._global_ai_policy()
        return {
            key: list(configured.get(key, GLOBAL_POLICY_DEFAULTS[key]))
            if isinstance(configured.get(key, GLOBAL_POLICY_DEFAULTS[key]), list)
            else configured.get(key, GLOBAL_POLICY_DEFAULTS[key])
            for key in GLOBAL_AI_POLICY_KEYS
        }

    def _global_policy_for_group(self, group_openid: str) -> dict[str, Any]:
        policies = self._configured_global_policies()
        if not policies:
            return self._legacy_global_policy()
        for policy in policies:
            if not bool(policy.get("enabled", True)):
                continue
            groups = self._policy_group_openids(policy)
            if not groups or group_openid in groups:
                # A profile saved by an older version may contain only media
                # fields.  Preserve the configured top-level AI/keyword
                # behavior instead of silently turning it off for that group.
                inherited = self._legacy_global_policy()
                return {
                    **{
                        key: (list(value) if isinstance(value, list) else value)
                        for key, value in inherited.items()
                        if key in GLOBAL_INHERIT_POLICY_KEYS and key not in policy
                    },
                    # Old saves may still contain AI/OCR fields.  Ignore those
                    # copies at read time; the top-level policy is authoritative.
                    **{
                        key: value
                        for key, value in policy.items()
                        if key not in GLOBAL_AI_POLICY_KEYS
                    },
                }
        return {}

    def _set_global_policy_value_for_group(
        self, group_openid: str, key: str, value: Any
    ) -> None:
        policies = self._configured_global_policies()
        if not policies:
            self.config[key] = value
            return
        def profile_id_for_group() -> str:
            base = re.sub(r"[^A-Za-z0-9._:-]", "-", group_openid)[:48]
            base = f"group-{base or 'default'}"
            used_ids = {str(item.get("profile_id") or "") for item in policies}
            candidate = base
            suffix = 2
            while candidate in used_ids:
                candidate = f"{base}-{suffix}"
                suffix += 1
            return candidate

        def clone_for_group(template: dict[str, Any]) -> dict[str, Any]:
            created = {
                key_name: (list(item) if isinstance(item, list) else item)
                for key_name, item in template.items()
                if key_name in GLOBAL_SCOPED_POLICY_KEYS
            }
            created.update(
                {
                    "__template_key": "global_policy",
                    "profile_id": profile_id_for_group(),
                    "name": f"群内设置策略 {group_openid[:8]}",
                    "enabled": True,
                    "group_openids": [group_openid],
                    key: value,
                }
            )
            for media_key in GLOBAL_MEDIA_POLICY_KEYS:
                created.setdefault(media_key, GLOBAL_POLICY_DEFAULTS[media_key])
            return created

        for index, policy in enumerate(policies):
            if not bool(policy.get("enabled", True)):
                continue
            groups = self._policy_group_openids(policy)
            if not groups or group_openid in groups:
                # A button is scoped to one group. Split a shared or all-group
                # profile so changing it cannot silently affect other groups.
                if groups == [group_openid]:
                    policy[key] = value
                    return
                if len(policies) >= 50:
                    raise ValueError("全局策略已达到 50 套上限，请先在 WebUI 合并策略")
                created = clone_for_group(policy)
                if groups:
                    policy["group_openids"] = [
                        item for item in groups if item != group_openid
                    ]
                policies.insert(index, created)
                self.config[GLOBAL_POLICIES_KEY] = policies
                return
        if len(policies) >= 50:
            raise ValueError("全局策略已达到 50 套上限，请先在 WebUI 合并策略")
        template = next(
            (policy for policy in policies if bool(policy.get("enabled", True))),
            policies[0] if policies else {},
        )
        created = clone_for_group(template)
        policies.append(created)
        self.config[GLOBAL_POLICIES_KEY] = policies

    def _global_policy_scope_warnings(
        self, bound_group_openids: set[str] | list[str]
    ) -> list[dict[str, Any]]:
        """Describe overlapping enabled scopes without rejecting list-order rules."""
        bound = {str(item).strip() for item in bound_group_openids if str(item).strip()}
        scoped: list[tuple[str, str, set[str], bool]] = []
        for index, policy in enumerate(self._configured_global_policies(), 1):
            if not bool(policy.get("enabled", True)):
                continue
            raw_groups = set(self._policy_group_openids(policy))
            effective = raw_groups or bound
            if not effective:
                continue
            scoped.append(
                (
                    str(policy.get("profile_id") or f"profile-{index}"),
                    str(policy.get("name") or f"全局策略 {index}"),
                    effective,
                    not raw_groups,
                )
            )
        warnings: list[dict[str, Any]] = []
        for index, first in enumerate(scoped):
            for second in scoped[index + 1 :]:
                overlap = sorted(first[2] & second[2])
                if not overlap:
                    continue
                warnings.append(
                    {
                        "first_profile_id": first[0],
                        "first_name": first[1],
                        "second_profile_id": second[0],
                        "second_name": second[1],
                        "group_openids": overlap[:50],
                        "all_groups_overlap": first[3] or second[3],
                    }
                )
        return warnings[:100]

    @staticmethod
    def _policy_value(policy: dict[str, Any], key: str) -> Any:
        default = GLOBAL_POLICY_DEFAULTS[key]
        value = policy.get(key, default)
        return list(value) if isinstance(value, list) else value

    def _condition_settings(self, entry: dict[str, Any] | None) -> dict[str, Any]:
        if entry is None:
            return {"enabled": False}
        policy = self._global_policy_for_group(str(entry.get("group_openid") or ""))
        logic = str(entry.get("condition_logic") or "all")
        fallback = str(entry.get("fallback_action") or "pending")
        if logic not in CONDITION_LOGICS:
            raise ValueError("条件组合只能是 all 或 any")
        if fallback not in FALLBACK_ACTIONS:
            raise ValueError("兜底动作只能是 pending、decline 或 approve")
        uid_check_enabled = bool(entry.get("uid_check_enabled", True))
        return {
            "enabled": bool(entry.get("uid_review_enabled", False)),
            "uid_check_enabled": uid_check_enabled,
            "uid_exists_auto_approve": uid_check_enabled
            and bool(entry.get("uid_exists_auto_approve", False)),
            "global_reject_keywords": parse_keywords(
                str(self._policy_value(policy, "global_reject_keywords") or "")
            ),
            "approve_keywords": parse_keywords(
                str(entry.get("approve_keywords") or "")
            ),
            "reject_keywords": parse_keywords(
                str(
                    entry.get("reject_keywords")
                    or entry.get("uid_reject_keywords")
                    or ""
                )
            ),
            "condition_logic": logic,
            "fallback_action": fallback,
            "fallback_human_verify_enabled": bool(
                entry.get("fallback_human_verify_enabled", False)
            ),
        }

    @staticmethod
    def _bounded_int(
        value: Any,
        default: int,
        minimum: int,
        maximum: int,
    ) -> int:
        try:
            value = int(value)
        except (TypeError, ValueError):
            return default
        return min(maximum, max(minimum, value))

    def _verification_policy(self, group_openid: str) -> tuple[bool, int]:
        policy = self._global_policy_for_group(group_openid)
        return (
            bool(self._policy_value(policy, "verification_message_recall_enabled")),
            self._bounded_int(
                self._policy_value(policy, "verification_message_timeout_seconds"),
                120,
                15,
                600,
            ),
        )

    def _moderation_settings(self, entry: dict[str, Any] | None) -> dict[str, Any]:
        entry = entry or {}
        configured_policies = self._configured_global_policies()
        policy = self._global_policy_for_group(str(entry.get("group_openid") or ""))
        ai_policy = self._global_ai_policy()
        def configured_text(source: dict[str, Any], key: str, default: str) -> str:
            value = source.get(key, default)
            return default if value is None else str(value)

        def policy_or_legacy(key: str, legacy_key: str, default: Any) -> Any:
            if key in policy:
                return self._policy_value(policy, key)
            if configured_policies and not policy:
                return default
            return entry.get(legacy_key, default)

        minimum = self._bounded_int(
            policy_or_legacy(
                "global_repeat_mute_min_seconds", "repeat_mute_min_seconds", 60
            ),
            60,
            1,
            2_592_000,
        )
        maximum = self._bounded_int(
            policy_or_legacy(
                "global_repeat_mute_max_seconds", "repeat_mute_max_seconds", 600
            ),
            600,
            minimum,
            2_592_000,
        )
        return {
            "enabled": bool(entry.get("moderation_enabled", False)),
            "exempt_admins": bool(entry.get("moderation_exempt_admins", True)),
            "global_member_blacklist": parse_member_list(
                self._policy_value(policy, "global_member_blacklist")
            ),
            "global_member_whitelist": parse_member_list(
                self._policy_value(policy, "global_member_whitelist")
            ),
            "global_blacklist_reply": str(
                configured_text(
                    policy,
                    "global_blacklist_reply",
                    "成员命中群聊黑名单，消息已撤回。",
                )
            ),
            "global_blacklist_at": bool(
                self._policy_value(policy, "global_blacklist_at_member")
            ),
            "member_blacklist": parse_member_list(entry.get("member_blacklist", "")),
            "member_whitelist": parse_member_list(entry.get("member_whitelist", "")),
            "blacklist_reply": str(
                configured_text(
                    entry,
                    "blacklist_reply",
                    "成员命中本群黑名单，消息已撤回。",
                )
            ),
            "blacklist_at": bool(entry.get("blacklist_at_member", True)),
            "global_keywords": parse_keywords(
                str(self._policy_value(policy, "global_message_reject_keywords") or "")
            ),
            "global_keyword_reply": str(
                configured_text(
                    policy,
                    "global_message_reject_reply",
                    "消息命中全局禁止关键词，已撤回。",
                )
            ),
            "global_keyword_at": bool(
                self._policy_value(policy, "global_message_reject_at_member")
            ),
            "keywords": parse_keywords(str(entry.get("message_reject_keywords") or "")),
            "keyword_reply": str(
                configured_text(
                    entry,
                    "message_reject_reply",
                    "消息命中本群禁止关键词，已撤回。",
                )
            ),
            "keyword_at": bool(entry.get("message_reject_at_member", True)),
            "ai_enabled": bool(self._policy_value(ai_policy, GLOBAL_AI_ENABLED_KEY)),
            "ai_provider_id": str(
                self._policy_value(ai_policy, GLOBAL_AI_PROVIDER_KEY) or ""
            ).strip(),
            "ai_fallback_provider_ids": normalize_provider_ids(
                self._policy_value(ai_policy, GLOBAL_AI_FALLBACKS_KEY)
            ),
            "ai_confirm_provider_id": str(
                self._policy_value(ai_policy, GLOBAL_AI_CONFIRM_PROVIDER_KEY) or ""
            ).strip(),
            "ai_confirm_fallback_provider_ids": normalize_provider_ids(
                self._policy_value(ai_policy, GLOBAL_AI_CONFIRM_FALLBACKS_KEY)
            ),
            "ai_timeout": self._bounded_int(
                self._policy_value(ai_policy, GLOBAL_AI_TIMEOUT_KEY),
                AI_REVIEW_TOTAL_TIMEOUT_SECONDS,
                5,
                120,
            ),
            "ai_images_enabled": bool(
                self._policy_value(ai_policy, GLOBAL_AI_IMAGES_KEY)
            ),
            "ai_block_threshold": self._bounded_int(
                self._policy_value(ai_policy, GLOBAL_AI_BLOCK_THRESHOLD_KEY),
                AI_REVIEW_DEFAULT_BLOCK_THRESHOLD,
                50,
                100,
            ),
            "ai_action": (
                str(self._policy_value(ai_policy, GLOBAL_AI_ACTION_KEY) or "record_only")
                if str(self._policy_value(ai_policy, GLOBAL_AI_ACTION_KEY) or "record_only")
                in AI_REVIEW_ACTIONS
                else "record_only"
            ),
            "ai_reply": str(
                configured_text(
                    ai_policy,
                    "global_ai_reject_reply",
                    "消息未通过 AI 内容审核，已撤回。",
                )
            ),
            "ai_at": bool(
                self._policy_value(ai_policy, "global_ai_reject_at_member")
            ),
            "global_image_keywords": parse_keywords(
                str(self._policy_value(policy, GLOBAL_IMAGE_KEYWORDS_KEY) or "")
            ),
            "global_image_reply": str(
                configured_text(
                    policy,
                    "global_image_reject_reply",
                    "图片文字命中全局禁止关键词，已撤回。",
                )
            ),
            "global_image_at": bool(
                self._policy_value(policy, "global_image_reject_at_member")
            ),
            "image_keyword_enabled": bool(
                entry.get("image_keyword_review_enabled", False)
            ),
            "image_keywords": parse_keywords(
                str(entry.get("image_reject_keywords") or "")
            ),
            "image_keyword_reply": str(
                configured_text(
                    entry,
                    "image_reject_reply",
                    "图片文字命中本群禁止关键词，已撤回。",
                )
            ),
            "image_keyword_at": bool(entry.get("image_reject_at_member", True)),
            "image_ocr_enabled": bool(
                self._policy_value(ai_policy, GLOBAL_IMAGE_OCR_ENABLED_KEY)
            ),
            "image_ocr_provider_id": str(
                self._policy_value(ai_policy, GLOBAL_IMAGE_OCR_PROVIDER_KEY) or ""
            ).strip(),
            "image_ocr_timeout": self._bounded_int(
                self._policy_value(ai_policy, GLOBAL_IMAGE_OCR_TIMEOUT_KEY),
                IMAGE_OCR_DEFAULT_TIMEOUT_SECONDS,
                2,
                30,
            ),
            "image_ocr_max_images": self._bounded_int(
                self._policy_value(ai_policy, GLOBAL_IMAGE_OCR_MAX_IMAGES_KEY),
                IMAGE_OCR_DEFAULT_MAX_IMAGES,
                1,
                3,
            ),
            "keyword_reply_cooldown_seconds": self._bounded_int(
                self._policy_value(policy, "keyword_reply_cooldown_seconds"),
                0,
                0,
                3_600,
            ),
            "keyword_reply_recall_seconds": self._bounded_int(
                self._policy_value(policy, "keyword_reply_recall_seconds"),
                0,
                0,
                120,
            ),
            "image_enabled": bool(
                policy_or_legacy(
                    "global_image_spam_enabled", "image_spam_enabled", False
                )
            ),
            "image_count": self._bounded_int(
                policy_or_legacy("global_image_spam_count", "image_spam_count", 5),
                5,
                2,
                20,
            ),
            "image_window": self._bounded_int(
                policy_or_legacy(
                    "global_image_spam_window_seconds",
                    "image_spam_window_seconds",
                    15,
                ),
                15,
                3,
                120,
            ),
            "image_group_min_members": self._bounded_int(
                policy_or_legacy(
                    "global_image_spam_group_min_members",
                    "image_spam_group_min_members",
                    2,
                ),
                2,
                2,
                10,
            ),
            "image_recall_count": self._bounded_int(
                policy_or_legacy(
                    "global_image_spam_recall_count", "image_spam_recall_count", 5
                ),
                5,
                1,
                50,
            ),
            "image_spam_reply": str(
                policy_or_legacy(
                    "global_image_spam_reply",
                    "image_spam_reply",
                    "检测到连续发送图片或表情，相关消息已撤回。",
                )
            ),
            "image_spam_at": bool(
                policy_or_legacy(
                    "global_image_spam_at_member", "image_spam_at_member", True
                )
            ),
            "repeat_enabled": bool(
                policy_or_legacy(
                    "global_repeat_review_enabled", "repeat_review_enabled", False
                )
            ),
            "repeat_count": self._bounded_int(
                policy_or_legacy("global_repeat_count", "repeat_count", 4),
                4,
                3,
                20,
            ),
            "repeat_window": self._bounded_int(
                policy_or_legacy(
                    "global_repeat_window_seconds", "repeat_window_seconds", 30
                ),
                30,
                5,
                120,
            ),
            "repeat_mute_min": minimum,
            "repeat_mute_max": maximum,
            "repeat_reply": str(
                policy_or_legacy(
                    "global_repeat_reply",
                    "repeat_reply",
                    "检测到集中复读，已随机禁言一名参与者。",
                )
            ),
            "repeat_at": bool(
                policy_or_legacy(
                    "global_repeat_at_member", "repeat_at_member", True
                )
            ),
            "rate_enabled": bool(
                self._policy_value(policy, "global_rate_limit_enabled")
            ),
            "rate_count": self._bounded_int(
                self._policy_value(policy, "global_rate_limit_count"),
                8,
                2,
                100,
            ),
            "rate_window": self._bounded_int(
                self._policy_value(policy, "global_rate_limit_window_seconds"),
                10,
                3,
                120,
            ),
            "rate_recall_count": self._bounded_int(
                self._policy_value(policy, "global_rate_limit_recall_count"),
                5,
                1,
                50,
            ),
            "rate_reply": str(
                configured_text(
                    policy,
                    "global_rate_limit_reply",
                    "消息发送过于频繁，相关消息已撤回。",
                )
            ),
            "rate_at": bool(
                self._policy_value(policy, "global_rate_limit_at_member")
            ),
        }

    @staticmethod
    def _bilibili_uids(entry: dict[str, Any]) -> list[str]:
        return parse_bilibili_uids(str(entry.get("bilibili_uids") or ""))

    @staticmethod
    def _bilibili_dynamic_type(value: Any) -> str:
        return {
            "DYNAMIC_TYPE_AV": "视频",
            "DYNAMIC_TYPE_DRAW": "图文",
            "DYNAMIC_TYPE_WORD": "文字",
            "DYNAMIC_TYPE_FORWARD": "转发",
            "DYNAMIC_TYPE_ARTICLE": "专栏",
            "DYNAMIC_TYPE_LIVE_RCMD": "直播",
            "DYNAMIC_TYPE_UGC_SEASON": "合集",
            "DYNAMIC_TYPE_PGC": "番剧",
        }.get(str(value or "").upper(), "动态")

    @staticmethod
    def _bilibili_display_text(value: Any) -> str:
        text = " ".join(str(value or "").split()).strip()
        return "" if text in {"", "-", "--", "—", "暂无", "暂无内容"} else text

    @staticmethod
    def _bilibili_markdown_image(
        value: Any,
        *,
        width: Any = 0,
        height: Any = 0,
    ) -> str:
        url = str(value or "").strip()
        if url.startswith("//"):
            url = "https:" + url
        candidates = bilibili_media_url_candidates(url)
        if not candidates:
            return ""
        # Prefer the suffix-free source image.  QQ/Markdown otherwise keeps
        # the thumbnail's tiny intrinsic size even when the original exists.
        url = candidates[-1]
        try:
            source_width = int(width)
            source_height = int(height)
        except (TypeError, ValueError):
            source_width = source_height = 0
        if source_width > 0 and source_height > 0:
            # Keep portrait poster fallbacks readable when the rich card is
            # unavailable, while preserving the source aspect ratio.
            scale = min(600 / source_width, 760 / source_height)
            display_width = max(1, int(source_width * scale))
            display_height = max(1, int(source_height * scale))
            return f"![封面 #{display_width}px #{display_height}px]({url})"
        return f"![封面 #300px #169px]({url})"

    @staticmethod
    def _markdown_fallback_text(value: str) -> str:
        text = re.sub(
            r"!\[[^\]]*\]\(https?://[^)]+\)\s*",
            "",
            str(value or ""),
        )
        text = re.sub(
            r"\[([^\]]+)\]\((https?://[^)]+)\)",
            r"\1：\2",
            text,
        )
        text = re.sub(r"(?m)^(?:#{1,6}\s+|>\s*)", "", text)
        text = re.sub(r"(?m)^\s*\*{3}\s*$", "", text)
        return text.replace("**", "").replace("\\", "").strip()

    def _ensure_native_mode(self, group_openid: str) -> None:
        entry = self._group_config(group_openid)
        if self._condition_settings(entry)["enabled"]:
            raise ValueError("当前群已启用条件审核，不能同时使用 QQ 号码白名单策略")

    def _platform_clients(self) -> dict[str, Any]:
        clients = {}
        for platform in self._qq_platforms():
            platform_id = str(getattr(platform.meta(), "id", "") or "")
            if platform_id:
                clients[platform_id] = platform.get_client()
        return clients

    def _uid_review_entries(self) -> list[tuple[str, str, dict[str, Any]]]:
        entries = self.config.get("auto_review_groups") or []
        if not isinstance(entries, list):
            self.logger.warning("WebUI 自动审核配置格式错误")
            return []

        result = []
        seen = set()
        for entry in entries:
            if (
                not isinstance(entry, dict)
                or bool(entry.get("enabled", False))
                or bool(entry.get("managed_strategy_id"))
            ):
                continue
            try:
                settings = self._condition_settings(entry)
            except ValueError as exc:
                self.logger.warning("跳过无效的条件审核配置：%s", exc)
                continue
            group_openid = str(entry.get("group_openid") or "").strip()
            platform_id = str(entry.get("platform_id") or "").strip()
            key = (platform_id, group_openid)
            if not settings["enabled"] or not all(key) or key in seen:
                continue
            seen.add(key)
            result.append((platform_id, group_openid, settings))
        return result

    def _review_interval(self) -> int:
        try:
            value = int(self.config.get("uid_review_interval_seconds", 60))
        except (TypeError, ValueError):
            return 60
        return min(600, max(15, value))

    async def _poll_uid_group(
        self,
        client: Any,
        platform_id: str,
        group_openid: str,
        settings: dict[str, Any],
    ) -> None:
        api = QQGroupAPI(client)
        key = (platform_id, group_openid)
        cursor = self._poll_cursors.get(key, "")
        try:
            data = await api.list_join_requests(
                group_openid,
                limit=50,
                cursor=cursor,
            )
        except QQAPIError:
            if cursor:
                self._poll_cursors.pop(key, None)
            raise
        self._poll_cursors[key] = str(data.get("next_cursor") or "")

        for request in data.get("list") or []:
            if (
                not isinstance(request, dict)
                or request.get("apply_source") != "self_apply"
            ):
                continue
            member_openid = str(request.get("member_openid") or "")
            join_request_id = str(request.get("join_request_id") or "")
            if not member_openid or not join_request_id:
                continue
            # Keep the request before processing it.  If a QQ-native strategy
            # or an administrator approves it outside this plugin, the first
            # member message can still trigger the configured welcome.
            self._remember_welcome_request(
                group_openid,
                member_openid,
                request,
            )
            verified_uid: str | None = None
            approved_by_conditions = False
            fallback_approved = False

            text = verification_text(request)
            global_keyword = matched_keyword(
                text, settings.get("global_reject_keywords", [])
            )
            keyword = matched_keyword(text, settings["reject_keywords"])
            if self.management.match(group_openid, member_openid, str(request.get("union_openid") or "")):
                op, reason = "decline", "未通过入群审核"
            elif global_keyword:
                op, reason = "decline", "验证消息包含全局拒绝关键词"
            elif keyword:
                op, reason = "decline", "验证消息包含拒绝关键词"
            else:
                checks = []
                uid_direct = bool(settings.get("uid_exists_auto_approve", False))
                uid_direct_passed = False
                binding_conflict = False
                failure_reason = "未满足自动审核条件"
                approve_keywords = settings["approve_keywords"]
                if approve_keywords:
                    keyword_ok = bool(matched_keyword(text, approve_keywords))
                    checks.append(keyword_ok)
                    if not keyword_ok:
                        failure_reason = "验证消息未包含通过关键词"

                logic = settings["condition_logic"]
                uid_needed = bool(settings["uid_check_enabled"])
                if (logic == "all" and False in checks and not uid_direct) or (
                    logic == "any" and True in checks
                ):
                    uid_needed = False

                if uid_needed:
                    uid = parse_request_bilibili_uid(request)
                    if uid is None:
                        checks.append(False)
                        failure_reason = "未提供有效的 B 站 UID"
                    else:
                        identity = self._request_identity(
                            request,
                            group_openid,
                            member_openid,
                        )
                        conflict = self._uid_binding_conflict(uid, identity)
                        if conflict is not None:
                            checks.append(False)
                            binding_conflict = True
                            failure_reason = "该 B 站 UID 已绑定其他 QQ 用户"
                            exists = False
                        else:
                            exists = None
                        if exists is None:
                            if time.monotonic() < self._bilibili_retry_at:
                                continue
                            try:
                                exists = await bilibili_uid_exists(uid)
                            except BilibiliLookupError as exc:
                                self._bilibili_retry_at = time.monotonic() + max(
                                    60,
                                    self._review_interval(),
                                )
                                self.logger.warning(
                                    "B 站 UID 查询暂不可用，本轮保留待审申请：%s",
                                    exc,
                                )
                                continue
                            checks.append(exists)
                        if exists and uid_direct:
                            uid_direct_passed = True
                            verified_uid = uid
                        elif exists:
                            verified_uid = uid
                        elif not exists:
                            if not binding_conflict:
                                failure_reason = "B 站 UID 不存在"

                passed = uid_direct_passed or (
                    bool(checks) and (all(checks) if logic == "all" else any(checks))
                )
                if binding_conflict:
                    op, reason = "decline", failure_reason
                elif passed:
                    op, reason = "approve", ""
                    approved_by_conditions = True
                else:
                    op = settings["fallback_action"]
                    if op == "pending":
                        continue
                    reason = failure_reason if op == "decline" else ""
                    fallback_approved = op == "approve"

            try:
                await self._approve_request(
                    api,
                    group_openid,
                    member_openid,
                    join_request_id,
                    op=op,
                    reject_reason=reason,
                )
            except QQAPIError as exc:
                self.logger.warning(
                    "自动处理 QQ 入群申请失败：group=%s request=%s error=%s",
                    group_openid,
                    join_request_id,
                    exc,
                )
                if exc.status == 429:
                    return
                continue
            self.logger.info(
                "已自动%s QQ 入群申请：group=%s request=%s",
                "同意" if op == "approve" else "拒绝",
                group_openid,
                join_request_id,
            )
            if op != "approve":
                self._forget_welcome_request(group_openid, member_openid)
            if op == "approve":
                try:
                    await self._send_welcome_messages(
                        client,
                        group_openid,
                        member_openid,
                        request={
                            **request,
                            "uid": verified_uid or self._uid_for_member(
                                group_openid, member_openid
                            ),
                        },
                    )
                except Exception as exc:  # noqa: BLE001 - welcome is best effort
                    self.logger.warning("自动审批后发送入群欢迎失败：%s", exc)
            if op == "approve" and verified_uid and approved_by_conditions:
                try:
                    await self._bind_uid_identity(
                        verified_uid,
                        request,
                        group_openid,
                        member_openid,
                        group_name=str((self._group_config(group_openid) or {}).get("group_name") or ""),
                    )
                except Exception:
                    self.logger.exception("保存 UID 身份绑定失败")
            if (
                op == "approve"
                and fallback_approved
                and settings.get("fallback_human_verify_enabled")
            ):
                try:
                    await self._mark_suspicious(
                        request,
                        group_openid,
                        member_openid,
                        "入群条件未通过，由兜底规则同意",
                        uid=verified_uid or self._uid_for_member(
                            group_openid, member_openid
                        ),
                        group_name=str((self._group_config(group_openid) or {}).get("group_name") or ""),
                    )
                    await self._send_verification_challenge(
                        client,
                        group_openid,
                        member_openid,
                    )
                except Exception as exc:  # noqa: BLE001 - retry on first message
                    self.logger.warning(
                        "发送入群真人验证失败，将在用户发言时重试：%s", exc
                    )

    async def _log_poll_failure(
        self,
        client: Any,
        platform_id: str,
        group_openid: str,
        exc: Exception,
    ) -> None:
        entry = self._group_config(group_openid)
        group_name = str((entry or {}).get("group_name") or "-")
        key = (platform_id, group_openid)
        role = self._permission_diagnostics.get(key, "-")
        if (
            isinstance(exc, QQAPIError)
            and exc.err_code in GROUP_PERMISSION_ERROR_CODES
            and role == "-"
        ):
            try:
                state = await QQGroupAPI(client).get_bot_state(group_openid)
                role = str(state.get("member_role") or "unknown")
            except (QQAPIError, AttributeError, TypeError, ValueError) as state_exc:
                role = f"查询失败：{state_exc}"
            self._permission_diagnostics[key] = role
        self.logger.warning(
            "轮询 QQ 入群申请失败：group_name=%s group=%s platform=%s "
            "bot_role=%s error=%s",
            group_name,
            group_openid,
            platform_id,
            role,
            exc,
        )

    async def _uid_review_loop(self) -> None:
        await asyncio.sleep(5)
        while True:
            try:
                clients = self._platform_clients()
                polled: set[tuple[str, str]] = set()
                for platform_id, group_openid, settings in self._uid_review_entries():
                    client = clients.get(platform_id)
                    if client is None:
                        continue
                    try:
                        await self._poll_uid_group(
                            client,
                            platform_id,
                            group_openid,
                            settings,
                        )
                    except (
                        QQAPIError,
                        AttributeError,
                        TypeError,
                        ValueError,
                        RuntimeError,
                    ) as exc:
                        await self._log_poll_failure(
                            client,
                            platform_id,
                            group_openid,
                            exc,
                        )
                    else:
                        # Only suppress the second request when the UID poll
                        # actually completed.  A permission/network failure
                        # must leave the welcome-only fallback eligible.
                        polled.add((platform_id, group_openid))
                    await asyncio.sleep(2.1)
                # Native QQ approval and manual approval have no member-add
                # event in AstrBot.  Poll only groups with a welcome rule and
                # reuse the existing low-frequency join-request budget.
                for platform_id, group_openid in self._welcome_candidate_entries():
                    if (platform_id, group_openid) in polled:
                        continue
                    client = clients.get(platform_id)
                    if client is None:
                        continue
                    await self._poll_welcome_group(
                        client,
                        platform_id,
                        group_openid,
                    )
                    await asyncio.sleep(2.1)
            except Exception as exc:  # noqa: BLE001 - keep the background task alive
                self.logger.warning("QQ 入群审核后台任务本轮失败：%s", exc)
            await asyncio.sleep(self._review_interval())

    def _bilibili_subscriptions(self) -> dict[str, list[dict[str, Any]]]:
        result: dict[str, list[dict[str, Any]]] = {}
        entries = self.config.get("auto_review_groups") or []
        if not isinstance(entries, list):
            return result
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            group_openid = str(entry.get("group_openid") or "").strip()
            platform_id = str(entry.get("platform_id") or "").strip()
            if not group_openid or not platform_id:
                continue
            dynamic = bool(entry.get("bilibili_dynamic_enabled", False))
            live = bool(entry.get("bilibili_live_enabled", False))
            if not dynamic and not live:
                continue
            try:
                uids = self._bilibili_uids(entry)
            except ValueError as exc:
                self.logger.warning(
                    "跳过无效 B 站订阅配置：group=%s error=%s", group_openid, exc
                )
                continue
            for uid in uids:
                result.setdefault(uid, []).append(
                    {
                        "group_openid": group_openid,
                        "platform_id": platform_id,
                        "dynamic": dynamic,
                        "live": live,
                    }
                )
        return result

    async def _push_bilibili_message(
        self,
        targets: list[dict[str, Any]],
        text: str,
        kind: str,
        *,
        card_data: dict[str, Any] | None = None,
    ) -> bool:
        clients = self._platform_clients()
        eligible_targets = [target for target in targets if target.get(kind)]
        if not eligible_targets:
            return True
        if card_data:
            try:
                single_card = await self._render_bilibili_card(
                    {
                        **card_data,
                        "require_cover": bool(card_data.get("cover")),
                    }
                )
            except Exception as exc:  # noqa: BLE001 - Markdown is the fallback
                single_card = None
                self.logger.debug("B 站合并卡片不可用，降级单条 Markdown：%s", exc)
            success = True
            for target in eligible_targets:
                client = clients.get(str(target.get("platform_id") or ""))
                if client is None:
                    success = False
                    continue
                group_openid = str(target["group_openid"])
                if single_card is None:
                    try:
                        await self._send_group_markdown(
                            client,
                            group_openid,
                            text,
                            policy_auto_recall=False,
                        )
                    except Exception as exc:  # noqa: BLE001 - QQ boundary
                        try:
                            await self._send_group_text(
                                client,
                                group_openid,
                                self._markdown_fallback_text(text),
                                policy_auto_recall=False,
                            )
                        except Exception as fallback_exc:  # noqa: BLE001 - QQ boundary
                            success = False
                            self.logger.warning(
                                "发送 B 站单条推送失败：group=%s markdown=%s text=%s",
                                target.get("group_openid"),
                                exc,
                                fallback_exc,
                            )
                    continue
                try:
                    await self._send_group_card(
                        client,
                        group_openid,
                        single_card,
                        link=str(card_data.get("link") or ""),
                        link_label=str(card_data.get("link_label") or "查看原动态"),
                        policy_auto_recall=False,
                    )
                except Exception as exc:  # noqa: BLE001 - try one complete fallback
                    try:
                        await self._send_group_markdown(
                            client,
                            group_openid,
                            text,
                            policy_auto_recall=False,
                        )
                    except Exception:
                        try:
                            await self._send_group_text(
                                client,
                                group_openid,
                                self._markdown_fallback_text(text),
                                policy_auto_recall=False,
                            )
                        except Exception as fallback_exc:  # noqa: BLE001 - QQ boundary
                            success = False
                            self.logger.warning(
                                "发送 B 站单条推送失败：group=%s card=%s fallback=%s",
                                target.get("group_openid"),
                                exc,
                                fallback_exc,
                            )
            return success

        success = True
        for target in eligible_targets:
            client = clients.get(str(target.get("platform_id") or ""))
            if client is None:
                success = False
                continue
            group_openid = str(target["group_openid"])
            try:
                await self._send_group_markdown(
                    client,
                    group_openid,
                    text,
                    policy_auto_recall=False,
                )
            except Exception as exc:  # noqa: BLE001 - proactive QQ boundary
                try:
                    await self._send_group_text(
                        client,
                        group_openid,
                        self._markdown_fallback_text(text),
                        policy_auto_recall=False,
                    )
                except Exception as fallback_exc:  # noqa: BLE001 - QQ boundary
                    success = False
                    self.logger.warning(
                        "发送 B 站单条推送失败：group=%s markdown=%s text=%s",
                        target.get("group_openid"),
                        exc,
                        fallback_exc,
                    )
        return success

    async def _render_bilibili_card(self, card_data: dict[str, Any]) -> bytes:
        try:
            image = await asyncio.wait_for(
                asyncio.to_thread(render_bilibili_card, card_data),
                timeout=12,
            )
            if image.startswith(b"\x89PNG") and len(image) <= 8 * 1024 * 1024:
                return image
        except BilibiliCoverUnavailable:
            # Preserve the missing-cover signal so the caller can send one
            # complete Markdown fallback instead of a blank card.
            raise
        except Exception as exc:  # noqa: BLE001 - HTML remains a compatibility fallback
            self.logger.debug("B 站本地图片卡片不可用，尝试 AstrBot T2I：%s", exc)

        renderer = getattr(self, "html_render", None)
        if not callable(renderer):
            raise TypeError("AstrBot HTML 渲染不可用")
        html_data = dict(card_data)
        html_data.pop("require_cover", None)
        result = await asyncio.wait_for(
            renderer(
                tmpl=build_bilibili_card(**html_data),
                data={},
                return_url=False,
                options={
                    "full_page": True,
                    "type": "png",
                    "omit_background": True,
                    "scale": "css",
                    "timeout": 8_000,
                },
            ),
            timeout=10,
        )
        path: Path | None = None
        try:
            if isinstance(result, (bytes, bytearray)):
                image = bytes(result)
            elif isinstance(result, str):
                path = Path(result)
                if not path.is_file():
                    raise RuntimeError("AstrBot HTML 渲染未返回图片文件")
                image = path.read_bytes()
            else:
                raise TypeError("AstrBot HTML 渲染返回格式异常")
        finally:
            if path is not None:
                with suppress(OSError):
                    path.unlink()
        if not image.startswith((b"\x89PNG", b"\xff\xd8\xff")) or len(
            image
        ) > 8 * 1024 * 1024:
            raise RuntimeError("B 站图片卡片格式或大小异常")
        return image

    async def _send_group_card(
        self,
        client: Any,
        group_openid: str,
        image: bytes,
        *,
        link: str = "",
        link_label: str = "查看原动态",
        policy_auto_recall: bool = True,
    ) -> Any:
        # QQ accepts plain content together with msg_type=7 media.  Keeping the
        # named link here makes the complete push a single group message.
        media = await QQGroupAPI(client).upload_group_image(
            group_openid,
            image,
        )
        payload: dict[str, Any] = {
            "group_openid": group_openid,
            "msg_type": 7,
            "media": {"file_info": str(media["file_info"])},
        }
        if link:
            payload["content"] = f"{str(link_label or '查看原动态').strip()}：{link}"[:4000]
        sent = await client.api.post_group_message(
            **payload,
        )
        if policy_auto_recall:
            self._schedule_policy_recall(client, group_openid, sent)
        return sent

    async def _poll_bilibili_live(
        self,
        subscriptions: dict[str, list[dict[str, Any]]],
    ) -> bool:
        changed = False
        uids = [
            uid
            for uid, targets in subscriptions.items()
            if any(target.get("live") for target in targets)
        ]
        for start in range(0, len(uids), 100):
            statuses = await asyncio.to_thread(
                fetch_live_statuses, uids[start : start + 100]
            )
            for uid, current in statuses.items():
                previous = self._bilibili_state["live"].get(uid)
                transition = live_transition(previous, current)
                current_state = {
                    key: current.get(key)
                    for key in ("live_status", "live_time", "room_id", "uname", "title")
                }
                if transition is None:
                    delivered = True
                else:
                    name = self._markdown_text(current.get("uname") or f"UID {uid}")
                    title = self._markdown_text(
                        self._bilibili_display_text(current.get("title"))
                        or "未设置标题",
                        300,
                    )
                    room_id = str(current.get("room_id") or "").strip()
                    cover = self._bilibili_markdown_image(
                        current.get("user_cover")
                        or current.get("keyframe")
                        or current.get("cover")
                    )
                    if transition == "start":
                        sections = ["## 🔴 正在直播"]
                        if cover:
                            sections.append(cover)
                        sections.append(f"**{name}** · 直播中")
                        sections.extend(
                            [
                                f"**{title}**",
                                f"[进入直播间 ↗](https://live.bilibili.com/{room_id})",
                            ]
                        )
                        text = "\n\n".join(sections)
                    else:
                        sections = ["## ⚪ 直播结束"]
                        if cover:
                            sections.append(cover)
                        sections.extend(
                            [
                                f"**{name}**",
                                f"**{title}**",
                                "本场直播已结束。",
                                f"[查看直播间 ↗](https://live.bilibili.com/{room_id})",
                            ]
                        )
                        text = "\n\n".join(sections)
                    card_data = {
                        "author": current.get("uname") or f"UID {uid}",
                        "kind": "直播",
                        "timestamp": current.get("live_time") or "",
                        "title": current.get("title") or "未设置标题",
                        "cover": current.get("user_cover")
                        or current.get("keyframe")
                        or current.get("cover"),
                        "avatar": current.get("face") or current.get("avatar"),
                        "status": "正在直播" if transition == "start" else "直播结束",
                        "link": f"https://live.bilibili.com/{room_id}",
                        "link_label": (
                            "进入直播间" if transition == "start" else "查看直播间"
                        ),
                    }
                    delivered = await self._push_bilibili_message(
                        subscriptions.get(uid, []),
                        text,
                        "live",
                        card_data=card_data,
                    )
                if delivered and previous != current_state:
                    self._bilibili_state["live"][uid] = current_state
                    changed = True
        return changed

    async def _poll_bilibili_dynamics(
        self,
        subscriptions: dict[str, list[dict[str, Any]]],
    ) -> bool:
        cookie = str(self.config.get("bilibili_cookie") or "").strip()
        if not cookie:
            if time.monotonic() >= self._bilibili_push_warning_at:
                self.logger.warning("已启用 B 站动态推送，但尚未配置 B 站 Cookie")
                self._bilibili_push_warning_at = time.monotonic() + 600
            return False
        keys = await asyncio.to_thread(fetch_wbi_keys, cookie)
        changed = False
        now = time.monotonic()
        for uid, targets in subscriptions.items():
            if not any(target.get("dynamic") for target in targets):
                continue
            if now < self._bilibili_dynamic_retry_at.get(uid, 0):
                continue
            try:
                payload = await asyncio.to_thread(
                    fetch_space_dynamics,
                    uid,
                    cookie,
                    wbi_keys=keys,
                )
                items = parse_dynamic_items(payload)
            except (BilibiliAPIError, BilibiliConfigError, ValueError) as exc:
                self._bilibili_dynamic_retry_at[uid] = now + 600
                self.logger.warning("B 站动态轮询失败：uid=%s error=%s", uid, exc)
                continue
            state = self._bilibili_state["dynamic"].get(uid)
            if state is None:
                self._bilibili_state["dynamic"][uid] = {
                    "seen": [item["id"] for item in items[:100]],
                    "max_pub_ts": max(
                        (int(item.get("pub_ts") or 0) for item in items),
                        default=0,
                    ),
                }
                changed = True
                continue
            seen = {str(item) for item in state.get("seen") or []}
            baseline = self._bounded_int(state.get("max_pub_ts"), 0, 0, 4_000_000_000)
            new_items = sorted(
                (
                    item
                    for item in items
                    if item["id"] not in seen
                    and int(item.get("pub_ts") or 0) >= baseline
                ),
                key=lambda item: (int(item.get("pub_ts") or 0), item["id"]),
            )[:10]
            delivered_items = []
            for item in new_items:
                name = self._markdown_text(item.get("author") or f"UID {uid}")
                raw_title = self._bilibili_display_text(item.get("title"))
                raw_summary = "\n".join(
                    " ".join(line.split())
                    for line in str(item.get("text") or "").splitlines()
                    if line.split()
                ).strip()
                if raw_summary in {"-", "--", "—", "暂无", "暂无内容"}:
                    raw_summary = ""
                if raw_summary in {"新动态", "发布了新动态"}:
                    raw_summary = ""
                kind = self._bilibili_dynamic_type(item.get("type"))
                is_video = kind == "视频"
                title = (
                    self._markdown_text(raw_title, 300)
                    if raw_title and raw_title not in {"-", "新动态", "发布了新动态"}
                    else ""
                )
                summary = (
                    self._markdown_text(raw_summary, 600)
                    if raw_summary not in {"", "-", raw_title}
                    else ""
                )
                pub_ts = self._bounded_int(
                    item.get("pub_ts"), 0, 0, 4_000_000_000
                )
                meta = f"**{name}** · {kind}"
                if pub_ts:
                    meta += time.strftime(" · %m-%d %H:%M", time.localtime(pub_ts))
                cover = self._bilibili_markdown_image(
                    item.get("cover"),
                    width=item.get("cover_width"),
                    height=item.get("cover_height"),
                )
                sections = ["# B站视频" if is_video else "# B站动态", meta]
                gallery = item.get("images")
                gallery = gallery if isinstance(gallery, list) else []
                covers = [
                    value.get("url")
                    for value in gallery
                    if isinstance(value, dict) and value.get("url")
                ]
                if item.get("cover") and item.get("cover") not in covers:
                    covers.insert(0, item.get("cover"))
                has_poster = bool(covers and kind in {"图文", "转发"})
                image_only = bool(has_poster and not title and not summary)
                if image_only:
                    sections.append("图片动态：正文已包含在海报中。")
                if title:
                    sections.append(f"**{title}**")
                if summary:
                    sections.append(summary)
                markdown_images = [cover] if cover else []
                seen_covers = {str(item.get("cover") or "")}
                for image in gallery:
                    if not isinstance(image, dict):
                        continue
                    image_url = str(image.get("url") or "")
                    if not image_url or image_url in seen_covers:
                        continue
                    seen_covers.add(image_url)
                    rendered_image = self._bilibili_markdown_image(
                        image_url,
                        width=image.get("width"),
                        height=image.get("height"),
                    )
                    if rendered_image:
                        markdown_images.append(rendered_image)
                    if len(markdown_images) >= 3:
                        break
                sections.extend(markdown_images)
                if not cover and not title and not summary:
                    sections.append(f"**发布了一条{kind}动态**")
                link_label = "查看视频" if is_video else "查看原动态"
                sections.append(f"[{link_label} ↗]({item['url']})")
                text = "\n\n".join(sections)
                card_data = {
                    "author": item.get("author") or f"UID {uid}",
                    "kind": kind,
                    "timestamp": (
                        time.strftime("%m-%d %H:%M", time.localtime(pub_ts))
                        if pub_ts
                        else ""
                    ),
                    "title": raw_title
                    if raw_title and raw_title not in {"新动态", "发布了新动态"}
                    else "",
                    "summary": (
                        raw_summary[:600]
                        if raw_summary != raw_title
                        else ""
                    ),
                    "cover": item.get("cover"),
                    "covers": covers[:3],
                    "image_count": self._bounded_int(
                        item.get("image_count") or len(covers),
                        len(covers),
                        0,
                        99,
                    ),
                    "cover_width": item.get("cover_width", 0),
                    "cover_height": item.get("cover_height", 0),
                    # Some Bilibili draw posts have no API title/description:
                    # all copy is baked into the portrait poster itself.
                    "image_only": image_only,
                    "avatar": item.get("avatar"),
                    "status": "",
                    "link": item.get("url"),
                    "link_label": link_label,
                }
                if not await self._push_bilibili_message(
                    targets,
                    text,
                    "dynamic",
                    card_data=card_data,
                ):
                    break
                delivered_items.append(item)
            new_seen = list(
                dict.fromkeys([item["id"] for item in delivered_items] + list(seen))
            )[:100]
            new_max = max(
                [baseline, *(int(item.get("pub_ts") or 0) for item in delivered_items)]
            )
            if state.get("seen") != new_seen or state.get("max_pub_ts") != new_max:
                state["seen"] = new_seen
                state["max_pub_ts"] = new_max
                changed = True
            await asyncio.sleep(1)
        return changed

    async def _bilibili_loop(self) -> None:
        await asyncio.sleep(10)
        next_dynamic_at = 0.0
        while True:
            subscriptions = self._bilibili_subscriptions()
            changed = False
            now = time.monotonic()
            live_uids = {
                uid
                for uid, targets in subscriptions.items()
                if any(target.get("live") for target in targets)
            }
            dynamic_uids = {
                uid
                for uid, targets in subscriptions.items()
                if any(target.get("dynamic") for target in targets)
            }
            for uid in set(self._bilibili_state["live"]) - live_uids:
                self._bilibili_state["live"].pop(uid, None)
                changed = True
            for uid in set(self._bilibili_state["dynamic"]) - dynamic_uids:
                self._bilibili_state["dynamic"].pop(uid, None)
                self._bilibili_dynamic_retry_at.pop(uid, None)
                changed = True
            if live_uids and now >= self._bilibili_live_retry_at:
                try:
                    changed |= await self._poll_bilibili_live(subscriptions)
                except (BilibiliAPIError, BilibiliConfigError, ValueError) as exc:
                    self._bilibili_live_retry_at = now + 600
                    if now >= self._bilibili_push_warning_at:
                        self.logger.warning("B 站直播轮询失败，10 分钟后重试：%s", exc)
                        self._bilibili_push_warning_at = now + 600
                except Exception as exc:  # noqa: BLE001 - keep push loop alive
                    self._bilibili_live_retry_at = now + 60
                    self.logger.warning("B 站直播后台任务本轮失败：%s", exc)
            if dynamic_uids and now >= next_dynamic_at:
                try:
                    changed |= await self._poll_bilibili_dynamics(subscriptions)
                    next_dynamic_at = now + self._bounded_int(
                        self.config.get("bilibili_dynamic_interval_seconds"),
                        180,
                        60,
                        3600,
                    )
                except (BilibiliAPIError, BilibiliConfigError, ValueError) as exc:
                    next_dynamic_at = now + 600
                    if now >= self._bilibili_push_warning_at:
                        self.logger.warning("B 站动态轮询失败，10 分钟后重试：%s", exc)
                        self._bilibili_push_warning_at = now + 600
                except Exception as exc:  # noqa: BLE001 - keep push loop alive
                    next_dynamic_at = now + 60
                    self.logger.warning("B 站动态后台任务本轮失败：%s", exc)
            if changed:
                try:
                    await self._save_state()
                except Exception as exc:  # noqa: BLE001 - keep push loop alive
                    self.logger.warning("保存 B 站推送状态失败，下轮继续：%s", exc)
            await asyncio.sleep(
                self._bounded_int(
                    self.config.get("bilibili_live_interval_seconds"),
                    60,
                    30,
                    600,
                )
            )

    @staticmethod
    def _raw_data(event: AstrMessageEvent) -> dict[str, Any]:
        raw = event.message_obj.raw_message
        value = raw if isinstance(raw, dict) else getattr(raw, "raw_data", None)
        return value if isinstance(value, dict) else {}

    @classmethod
    def _author(cls, event: AstrMessageEvent) -> dict[str, Any]:
        raw = event.message_obj.raw_message
        author = getattr(raw, "author", None)
        payload = cls._raw_data(event).get("author")
        fields = dict(payload) if isinstance(payload, dict) else {}
        for key in ("member_openid", "member_role", "username", "member_nickname", "union_openid", "bot"):
            if key not in fields:
                value = author.get(key) if isinstance(author, dict) else getattr(author, key, None)
                if value is not None:
                    fields[key] = value
        return fields

    @staticmethod
    def _voice_asr_text(event: AstrMessageEvent) -> str:
        """Read QQ's native voice transcription from the preserved payload."""

        values: list[str] = []
        for attachment in QQGroupAdmin._raw_data(event).get("attachments") or []:
            if not isinstance(attachment, dict):
                continue
            value = " ".join(
                str(attachment.get("asr_refer_text") or "").split()
            ).strip()
            if value:
                values.append(value[:2_000])
        return "\n".join(dict.fromkeys(values))[:4_000]

    @staticmethod
    def _message_role(event: AstrMessageEvent) -> str:
        return str(QQGroupAdmin._author(event).get("member_role") or "member")

    @staticmethod
    def _image_urls(event: AstrMessageEvent) -> list[str]:
        urls = []
        for component in getattr(event.message_obj, "message", None) or []:
            if type(component).__name__ == "Image":
                url = str(
                    getattr(component, "url", "")
                    or getattr(component, "file", "")
                    or ""
                ).strip()
                if url:
                    urls.append(url)
        if urls:
            return urls
        for attachment in QQGroupAdmin._raw_data(event).get("attachments") or []:
            if not isinstance(attachment, dict):
                continue
            content_type = str(attachment.get("content_type") or "").lower()
            filename = str(attachment.get("filename") or "").lower()
            if content_type.startswith("image/") or filename.endswith(
                (".jpg", ".jpeg", ".png", ".gif", ".webp")
            ):
                url = str(attachment.get("url") or "").strip()
                if url:
                    if url.startswith("//"):
                        url = "https:" + url
                    urls.append(url)
        return urls

    @staticmethod
    def _image_like_counts(
        event: AstrMessageEvent,
        text: str,
        image_urls: list[str],
    ) -> tuple[int, int]:
        components = list(getattr(event.message_obj, "message", None) or [])
        component_count = sum(
            type(component).__name__ in {"Image", "Face"}
            for component in components
        )
        total = max(component_count, len(image_urls))
        if not total:
            return 0, 0
        if components:
            has_text = any(
                type(component).__name__ == "Plain"
                and str(getattr(component, "text", "") or "").strip()
                for component in components
            )
        else:
            has_text = bool(text.strip())
        return total, 0 if has_text else total

    @staticmethod
    def _event_marks_gif(event: AstrMessageEvent, url: str) -> bool:
        """Use QQ attachment metadata when a signed URL hides its file type."""

        target = str(url or "").strip()
        if target.startswith("//"):
            target = "https:" + target
        for attachment in QQGroupAdmin._raw_data(event).get("attachments") or []:
            if not isinstance(attachment, dict):
                continue
            candidate = str(attachment.get("url") or "").strip()
            if candidate.startswith("//"):
                candidate = "https:" + candidate
            if candidate != target:
                continue
            content_type = str(attachment.get("content_type") or "").lower()
            filename = str(attachment.get("filename") or "").lower()
            return content_type.split(";", 1)[0].strip() == "image/gif" or filename.endswith(
                ".gif"
            )
        return False

    @staticmethod
    def _ai_message_text(event: AstrMessageEvent, text: str) -> str:
        """Keep real text while dropping QQ media placeholders from AI review."""

        components = list(getattr(event.message_obj, "message", None) or [])
        voice_text = QQGroupAdmin._voice_asr_text(event)
        if components:
            values = [
                str(getattr(component, "text", "") or "").strip()
                for component in components
                if type(component).__name__ == "Plain"
                and str(getattr(component, "text", "") or "").strip()
            ]
            joined = "\n".join(values)
            if voice_text and voice_text.casefold() not in joined.casefold():
                values.append(f"[语音转文字]\n{voice_text}")
            return "\n".join(values)[:4000]
        cleaned = re.sub(
            r"\[(?:表情|Face):\[?[^\]\r\n]+\]?\]",
            " ",
            str(text or ""),
            flags=re.IGNORECASE,
        )
        cleaned = re.sub(
            r"\[(?:图片|Image)\]", " ", cleaned, flags=re.IGNORECASE
        )
        if voice_text and voice_text.casefold() not in cleaned.casefold():
            cleaned = f"{cleaned}\n[语音转文字]\n{voice_text}"
        return " ".join(cleaned.split())[:4000]

    async def _image_ocr_text(
        self,
        event: AstrMessageEvent,
        image_urls: list[str],
        provider_id: str,
        timeout_seconds: int,
        max_images: int,
    ) -> str:
        """Best-effort OCR used only when image keyword review is enabled."""

        values = [embedded_image_text(event)]
        urls = list(dict.fromkeys(image_urls))[: max(1, min(3, max_images))]
        deadline = time.monotonic() + max(2.0, float(timeout_seconds))
        for url in urls:
            remaining = deadline - time.monotonic()
            if remaining <= 0.5:
                break
            try:
                value = await self._bounded_media_thread(
                    ocr_image_url,
                    url,
                    float(timeout_seconds),
                    timeout=min(float(timeout_seconds) + 1, remaining),
                )
            except Exception as exc:  # noqa: BLE001 - OCR is fail-open
                self.logger.debug("本地图片 OCR 失败：%s", exc)
                value = ""
            if value:
                values.append(value)

        # A configured vision provider is an explicit opt-in fallback.  Keep it
        # behind the existing semaphore so OCR cannot create an unbounded queue.
        vision_urls = []
        if provider_id and urls:
            for url in urls:
                remaining = deadline - time.monotonic()
                if remaining <= 0.5:
                    break
                if is_remote_gif_ref(url) or self._event_marks_gif(event, url):
                    self.logger.debug("跳过不兼容视觉模型的 GIF 图片")
                    continue
                normalized = await self._bounded_media_thread(
                    normalize_vision_image_ref,
                    url,
                    timeout=min(3, remaining),
                )
                if normalized:
                    vision_urls.append(normalized)
                else:
                    self.logger.debug("跳过无法安全转换的 GIF 图片")
        if provider_id and vision_urls:
            try:
                remaining = deadline - time.monotonic()
                if remaining <= 0.5:
                    return "\n".join(
                        dict.fromkeys(value for value in values if value)
                    )[:8000]
                if self._ai_semaphore.locked():
                    self.logger.debug("AI 审核并发繁忙，跳过视觉 OCR")
                    return "\n".join(
                        dict.fromkeys(value for value in values if value)
                    )[:8000]
                async with asyncio.timeout(remaining):
                    async with self._ai_semaphore:
                        response = await self.context.llm_generate(
                            chat_provider_id=provider_id,
                            prompt=(
                                "只做图片文字转录，不进行内容审核。尽量原样输出可见文字；"
                                "看不清时输出空行，不要猜测，不要添加解释。"
                            ),
                            image_urls=vision_urls,
                            system_prompt="你是保守的 OCR 引擎，只转录图片中确实可见的文字。",
                        )
                if str(self._ai_response_field(response, "role") or "") != "err":
                    value = str(
                        self._ai_response_field(response, "completion_text") or ""
                    ).strip()
                    if value:
                        values.append(value)
            except Exception as exc:  # noqa: BLE001 - OCR is fail-open
                self.logger.debug("视觉模型图片 OCR 失败：%s", exc)
        return "\n".join(dict.fromkeys(value for value in values if value))[:8000]

    async def _bounded_media_thread(
        self,
        function: Any,
        *args: Any,
        timeout: float,
    ) -> Any:
        """Run one CPU/network media helper without queueing unbounded work."""

        if self._media_semaphore.locked():
            self.logger.debug("媒体处理繁忙，跳过本条图片 OCR/转换")
            return None
        await self._media_semaphore.acquire()

        runner: asyncio.Task[Any] | None = None
        released = False

        def release_after_worker(worker: asyncio.Task[Any]) -> None:
            nonlocal released
            if not released:
                released = True
                if runner is not None:
                    self._media_tasks.discard(runner)
                self._media_semaphore.release()
            if not worker.cancelled():
                worker.exception()

        async def run_worker() -> Any:
            worker = asyncio.create_task(
                asyncio.to_thread(function, *args),
                name="qqgroup-admin-media-worker",
            )
            worker.add_done_callback(release_after_worker)
            return await asyncio.shield(worker)

        runner = asyncio.create_task(
            run_worker(),
            name="qqgroup-admin-media-runner",
        )
        self._media_tasks.add(runner)
        try:
            return await asyncio.wait_for(
                asyncio.shield(runner),
                timeout=max(0.5, float(timeout)),
            )
        except asyncio.CancelledError:
            # The worker is shielded; its callback releases the gate after it
            # really exits, even when the plugin stops waiting early.
            raise
        except asyncio.TimeoutError:
            raise
        except Exception:
            if not released:
                released = True
                self._media_tasks.discard(runner)
                self._media_semaphore.release()
            raise

    @staticmethod
    def _ai_decision_details(value: str) -> tuple[str, int | None, str]:
        """Parse a decision only when it is the model's leading token."""

        text = str(value or "").strip()
        text = re.sub(
            r"^```(?:JSON)?\s*|\s*```$",
            "",
            text,
            flags=re.IGNORECASE,
        ).strip()
        decision = ""
        json_decision_parsed = False
        json_confidence: int | None = None
        leading = re.match(r"^(ALLOW|BLOCK)\b", text, re.IGNORECASE)
        if leading:
            decision = leading.group(1).upper()
        else:
            chinese = re.match(
                r"^(允许|通过|拦截|拒绝)(?=\s|[:：,，。；;.!！?？]|$)", text
            )
            if chinese:
                decision = (
                    "ALLOW" if chinese.group(1) in {"允许", "通过"} else "BLOCK"
                )
        # Some providers follow the requested schema literally and return a
        # JSON object instead of the one-line form.  Accept only a complete
        # object with an explicit decision; prose containing JSON remains
        # ambiguous and therefore fails open.
        if not decision and text.startswith("{") and text.endswith("}"):
            try:
                payload = json.loads(text)
            except (TypeError, ValueError):
                payload = None
            if isinstance(payload, dict):
                raw_decision = next(
                    (
                        payload.get(key)
                        for key in ("decision", "verdict", "action", "判定", "决定")
                        if payload.get(key) is not None
                    ),
                    "",
                )
                normalized = str(raw_decision or "").strip().upper()
                normalized = {
                    "允许": "ALLOW",
                    "通过": "ALLOW",
                    "拦截": "BLOCK",
                    "拒绝": "BLOCK",
                }.get(normalized, normalized)
                if normalized in {"ALLOW", "BLOCK"}:
                    decision = normalized
                    json_decision_parsed = True
                    confidence_key = next(
                        (
                            key
                            for key in ("confidence", "score", "置信度", "分数")
                            if key in payload
                        ),
                        "",
                    )
                    if confidence_key:
                        confidence_value = payload.get(confidence_key)
                        try:
                            numeric_confidence = (
                                float(confidence_value)
                                if not isinstance(confidence_value, bool)
                                else math.nan
                            )
                        except (TypeError, ValueError):
                            numeric_confidence = math.nan
                        if math.isfinite(numeric_confidence):
                            if 0 <= numeric_confidence <= 1:
                                numeric_confidence *= 100
                            if 0 <= numeric_confidence <= 100:
                                json_confidence = round(numeric_confidence)
                        if json_confidence is None:
                            # A supplied but invalid confidence makes the whole
                            # JSON verdict ambiguous so the next model can run.
                            decision = ""
                    reason_value = next(
                        (
                            payload.get(key)
                            for key in ("reason", "理由", "原因")
                            if payload.get(key) is not None
                        ),
                        "",
                    )
                    text = f"{normalized} REASON={reason_value}"
        confidence_match = (
            re.search(
                r"(?:CONFIDENCE|SCORE|置信度|分数)\s*[:=：]?\s*(\d+(?:\.\d+)?)",
                text,
                re.IGNORECASE,
            )
            if decision and not json_decision_parsed
            else None
        )
        confidence = json_confidence if json_decision_parsed else None
        if confidence_match:
            try:
                numeric_confidence = float(confidence_match.group(1))
            except ValueError:
                numeric_confidence = math.nan
            if math.isfinite(numeric_confidence):
                if 0 <= numeric_confidence <= 1:
                    numeric_confidence *= 100
                if 0 <= numeric_confidence <= 100:
                    confidence = round(numeric_confidence)
        reason_match = (
            re.search(
                r"(?:REASON|理由|原因)\s*[:=：]\s*(.+)",
                text,
                re.IGNORECASE,
            )
            if decision
            else None
        )
        reason = reason_match.group(1).strip() if reason_match else ""
        return decision, confidence, reason[:200]

    @staticmethod
    def _ai_decision(value: str, threshold: int) -> bool | None:
        """Return block/allow; ambiguous model output fails open."""

        decision, confidence, _reason = QQGroupAdmin._ai_decision_details(value)
        if decision == "ALLOW":
            return False
        if decision != "BLOCK" or confidence is None:
            return None
        return confidence >= max(50, min(100, int(threshold)))

    @staticmethod
    def _safe_ai_error(value: Any) -> str:
        """Keep provider failures useful without persisting credentials."""

        text = str(value or "").strip()
        text = re.sub(r"https?://\S+", "<url>", text)
        text = re.sub(r"(?i)\bBearer\s+\S+", "Bearer <redacted>", text)
        text = re.sub(
            r"(?i)\b(api[_ -]?key|access[_ -]?token|refresh[_ -]?token|secret|token)"
            r"\s*[:=]\s*\S+",
            r"\1=<redacted>",
            text,
        )
        text = re.sub(r"\bsk-[A-Za-z0-9][A-Za-z0-9_-]{7,}\b", "<redacted>", text)
        return text[:120] or "模型调用失败"

    @staticmethod
    def _ai_response_field(response: Any, name: str) -> Any:
        """Read provider responses across AstrBot versions and test doubles."""

        if isinstance(response, dict):
            return response.get(name)
        return getattr(response, name, None)

    def _provider_supports_image_input(self, provider_id: str) -> bool | None:
        """Resolve explicit provider/model image capability without network calls."""

        getter = getattr(self.context, "get_provider_by_id", None)
        if not callable(getter):
            return None
        try:
            provider = getter(provider_id)
            config = getattr(provider, "provider_config", None)
        except Exception:  # noqa: BLE001 - capability is an optional hint
            return None
        if not isinstance(config, dict) or "modalities" not in config:
            return None
        modalities = config.get("modalities")
        if isinstance(modalities, dict):
            modalities = modalities.get("input")
        if isinstance(modalities, str):
            modalities = re.split(r"[^a-z0-9_]+", modalities.lower())
        if not isinstance(modalities, (list, tuple, set)):
            return None
        return "image" in {str(item).strip().lower() for item in modalities}

    @classmethod
    def _ai_response_error(cls, response: Any) -> str:
        """Extract a useful, redacted error from ``role=err`` responses."""

        values: list[str] = []

        def collect(value: Any) -> None:
            if value is None:
                return
            if isinstance(value, dict):
                for key in ("message", "detail", "error", "code", "type"):
                    if key in value:
                        collect(value[key])
                return
            value = str(value).strip()
            if value:
                values.append(value)

        for field in ("completion_text", "error", "error_message", "message", "detail"):
            collect(cls._ai_response_field(response, field))
        chain = cls._ai_response_field(response, "result_chain")
        if chain is not None:
            try:
                collect(chain.get_plain_text())
            except Exception:  # noqa: BLE001 - provider compatibility
                pass
        for value in values:
            safe = cls._safe_ai_error(value)
            if safe and safe != "模型调用失败":
                return safe
        return "模型返回错误响应"

    async def _ai_blocks_message(
        self,
        event: AstrMessageEvent,
        text: str,
        image_urls: list[str],
        provider_id: str = "",
        fallback_provider_ids: Any = "",
        timeout_seconds: int = AI_REVIEW_TOTAL_TIMEOUT_SECONDS,
        image_review_enabled: bool = False,
        block_threshold: int = AI_REVIEW_DEFAULT_BLOCK_THRESHOLD,
        confirm_provider_id: str = "",
        result: dict[str, Any] | None = None,
        *,
        confirm_fallback_provider_ids: Any = "",
    ) -> bool:
        review_text = self._ai_message_text(event, text)
        total_timeout = self._bounded_int(
            timeout_seconds, AI_REVIEW_TOTAL_TIMEOUT_SECONDS, 5, 120
        )
        # The configured budget covers media preparation as well as every
        # provider attempt; otherwise image normalization can silently add
        # several seconds before the model timeout starts.
        deadline = time.monotonic() + total_timeout
        vision_urls = []
        if image_review_enabled:
            for url in list(dict.fromkeys(image_urls))[:AI_REVIEW_MAX_IMAGES]:
                remaining = deadline - time.monotonic()
                if remaining <= 0.5:
                    break
                if is_remote_gif_ref(url) or self._event_marks_gif(event, url):
                    self.logger.debug("跳过不兼容视觉模型的 GIF 图片")
                    continue
                try:
                    normalized = await self._bounded_media_thread(
                        normalize_vision_image_ref,
                        url,
                        timeout=min(3, remaining),
                    )
                except Exception as exc:  # noqa: BLE001 - one bad image is fail-open
                    self.logger.debug("图片视觉引用规范化失败，跳过该图片：%s", exc)
                    normalized = None
                if normalized:
                    vision_urls.append(normalized)
                else:
                    self.logger.debug("跳过无法安全转换的 GIF 图片")
        if not review_text and not vision_urls:
            return False
        prompt = (
            "审核以下 QQ 群消息。只有在明确的色情、暴力威胁、违法交易、诈骗引流、"
            "严重人身攻击/隐私泄露，或明确煽动自伤他伤时才拦截。普通吐槽、轻度脏话、"
            "玩笑、游戏术语、角色名、单个词和游戏/动漫截图中的文字必须放行。"
            "请只输出一行：ALLOW confidence=0-100 reason=... 或 "
            "BLOCK confidence=0-100 reason=...。\n消息："
            + (review_text if review_text else "[仅图片]")
        )

        async def generate_review(
            current_provider_id: str,
            system_prompt: str,
            call_timeout: float,
            allow_text_only_retry: bool = True,
            use_images: bool = True,
        ) -> Any:
            """Call one provider, retrying text-only when its vision input fails."""

            call_deadline = time.monotonic() + max(0.001, call_timeout)
            current_images = (vision_urls or None) if use_images else None
            retried_text_only = False
            while True:
                remaining_call = call_deadline - time.monotonic()
                if remaining_call <= 0:
                    raise asyncio.TimeoutError
                try:
                    async with asyncio.timeout(remaining_call):
                        if self._ai_semaphore.locked():
                            raise RuntimeError("AI 审核并发繁忙")
                        async with self._ai_semaphore:
                            response = await self.context.llm_generate(
                                chat_provider_id=current_provider_id,
                                prompt=prompt,
                                image_urls=current_images,
                                system_prompt=system_prompt,
                            )
                    if str(self._ai_response_field(response, "role") or "") == "err":
                        raise RuntimeError(
                            f"模型返回错误响应：{self._ai_response_error(response)}"
                        )
                    return response
                except Exception as exc:  # noqa: BLE001 - provider compatibility
                    error_text = str(exc).lower()
                    vision_error = any(
                        marker in error_text
                        for marker in (
                            "does not support vision",
                            "doesn't support vision",
                            "vision is not supported",
                            "vision not supported",
                            "does not support multimodal",
                            "doesn't support multimodal",
                            "multimodal is not supported",
                            "multimodal not supported",
                            "does not support multi-modal",
                            "multi-modal is not supported",
                            "does not support image",
                            "doesn't support image",
                            "image input is not supported",
                            "image input not supported",
                            "images are not supported",
                            "images not supported",
                            "不支持视觉",
                            "不支持多模态",
                            "不支持图片输入",
                            "不支持图像输入",
                            "视觉输入不支持",
                            "图片输入不支持",
                        )
                    )
                    if (
                        current_images
                        and review_text
                        and allow_text_only_retry
                        and not retried_text_only
                        and vision_error
                        and str(exc) != "AI 审核并发繁忙"
                    ):
                        retried_text_only = True
                        current_images = None
                        self.logger.debug(
                            "AI 视觉输入失败，改用同一模型文字审核：provider=%s",
                            current_provider_id,
                        )
                        continue
                    raise

        def plan_candidates(
            provider_ids: list[str],
        ) -> tuple[list[tuple[str, bool]], list[str]]:
            if not vision_urls:
                return [(value, False) for value in provider_ids], []
            visual = []
            text_only = []
            skipped = []
            for value in provider_ids:
                if self._provider_supports_image_input(value) is False:
                    if review_text:
                        text_only.append((value, False))
                    else:
                        skipped.append(value)
                else:
                    visual.append((value, True))
            return visual + text_only, skipped

        providers = []
        if provider_id:
            providers.append(provider_id)
        else:
            try:
                providers.append(
                    await self.context.get_current_chat_provider_id(
                        event.unified_msg_origin
                    )
                )
            except Exception as exc:  # noqa: BLE001 - fallback may still work
                self.logger.debug("读取当前 AI 审核模型失败：%s", exc)
        providers.extend(normalize_provider_ids(fallback_provider_ids))
        errors = []
        candidate_ids = list(
            dict.fromkeys(str(value or "").strip() for value in providers if value)
        )
        candidates, skipped_candidates = plan_candidates(candidate_ids)
        for skipped_provider in skipped_candidates:
            errors.append(f"{skipped_provider}: 不支持图片输入")
            self.logger.debug(
                "跳过不支持图片输入的 AI 审核模型：provider=%s",
                skipped_provider,
            )
        for index, (current_provider_id, use_images) in enumerate(candidates):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                errors.append("达到 AI 审核总超时")
                break
            # Split only across initial candidates. Confirmation is attempted
            # only after BLOCK and uses whatever budget remains.
            remaining_candidates = len(candidates) - index
            provider_timeout = max(
                1.0,
                remaining / max(1, remaining_candidates),
            )
            try:
                response = await generate_review(
                    current_provider_id,
                    (
                        "你是保守的群消息审核器，宁可放行不确定内容，"
                        "不得把普通聊天或游戏截图判为违规。"
                    ),
                    min(provider_timeout, remaining),
                    # Preserve the image for a later fallback model.  Only
                    # the last candidate may degrade to text-only, otherwise
                    # an image-capable fallback would never get a chance to
                    # review the attachment.
                    index == len(candidates) - 1,
                    use_images,
                )
                raw_decision = str(
                    self._ai_response_field(response, "completion_text") or ""
                )
                decision = self._ai_decision(raw_decision, block_threshold)
                if decision is None:
                    raise RuntimeError("模型未返回带置信度的 ALLOW/BLOCK")
                _, confidence, ai_reason = self._ai_decision_details(
                    raw_decision
                )
                if result is not None:
                    result.update(
                        {
                            "provider": current_provider_id,
                            "decision": "BLOCK" if decision else "ALLOW",
                            "confidence": confidence,
                            "reason": ai_reason,
                        }
                    )
                self.logger.debug(
                    "AI 群消息审核完成：provider=%s decision=%s",
                    current_provider_id,
                    "BLOCK" if decision else "ALLOW",
                )
                confirm_candidates = list(
                    dict.fromkeys(
                        [str(confirm_provider_id or "").strip()]
                        + normalize_provider_ids(confirm_fallback_provider_ids)
                    )
                )
                confirm_candidates = [
                    provider for provider in confirm_candidates if provider
                ][: 1 + MAX_AI_FALLBACK_PROVIDERS]
                if not decision or not confirm_candidates:
                    return decision

                def confirmation_failed(
                    detail: str,
                    provider: str,
                ) -> bool:
                    safe_detail = self._safe_ai_error(detail)
                    if result is not None:
                        result.update(
                            {
                                "confirm_provider": provider,
                                "confirm_decision": "ERROR",
                                "confirm_reason": safe_detail,
                                "confirmation_failed": True,
                            }
                        )
                    if time.monotonic() >= self._ai_warning_at:
                        self.logger.warning(
                            "AI 二次确认失败，本条仅记录未撤回：provider=%s error=%s",
                            provider,
                            safe_detail,
                        )
                        self._ai_warning_at = time.monotonic() + 300
                    return True
                confirm_errors: list[tuple[str, str]] = []
                confirm_candidates, skipped_confirm_candidates = plan_candidates(
                    confirm_candidates
                )
                confirm_errors.extend(
                    (provider, "确认模型不支持图片输入")
                    for provider in skipped_confirm_candidates
                )
                for confirm_index, (confirm_provider, use_images) in enumerate(
                    confirm_candidates
                ):
                    if confirm_provider in candidate_ids:
                        confirm_errors.append(
                            (confirm_provider, "确认模型与初判候选模型重复")
                        )
                        continue
                    confirm_remaining = deadline - time.monotonic()
                    if confirm_remaining <= 0:
                        confirm_errors.append(
                            (confirm_provider, "达到 AI 审核总超时")
                        )
                        break
                    remaining_confirm_candidates = len(confirm_candidates) - confirm_index
                    confirm_timeout = max(
                        1.0,
                        confirm_remaining / max(1, remaining_confirm_candidates),
                    )
                    try:
                        confirm_response = await generate_review(
                            confirm_provider,
                            (
                                "你是独立的群消息复核器，宁可放行不确定内容。"
                                "只按消息本身判断，不得扩大违规范围。"
                            ),
                            min(confirm_timeout, confirm_remaining),
                            confirm_index == len(confirm_candidates) - 1,
                            use_images,
                        )
                        raw_confirm = str(
                            self._ai_response_field(
                                confirm_response, "completion_text"
                            )
                            or ""
                        )
                        confirmed = self._ai_decision(raw_confirm, block_threshold)
                        if confirmed is None:
                            raise RuntimeError("模型未返回带置信度的 ALLOW/BLOCK")
                        _, confirm_confidence, confirm_reason = (
                            self._ai_decision_details(raw_confirm)
                        )
                        if result is not None:
                            result.update(
                                {
                                    "confirm_provider": confirm_provider,
                                    "confirm_decision": (
                                        "BLOCK" if confirmed else "ALLOW"
                                    ),
                                    "confirm_confidence": confirm_confidence,
                                    "confirm_reason": confirm_reason,
                                    "confirmation_failed": False,
                                }
                            )
                        self.logger.debug(
                            "AI 群消息二次确认完成：provider=%s decision=%s",
                            confirm_provider,
                            "BLOCK" if confirmed else "ALLOW",
                        )
                        return confirmed
                    except Exception as exc:  # noqa: BLE001 - try confirm fallback
                        if isinstance(exc, (asyncio.TimeoutError, TimeoutError)):
                            detail = "模型超时"
                        elif str(exc).startswith("模型返回错误响应") or str(exc) == (
                            "模型未返回带置信度的 ALLOW/BLOCK"
                        ):
                            detail = str(exc)
                        else:
                            detail = "模型调用失败"
                        confirm_errors.append((confirm_provider, detail))
                        self.logger.debug(
                            "AI 二次确认模型不可用：provider=%s error_type=%s",
                            confirm_provider,
                            type(exc).__name__,
                        )
                failed_provider = (
                    confirm_errors[-1][0]
                    if confirm_errors
                    else confirm_candidates[-1]
                )
                if len(confirm_candidates) == 1 and confirm_errors:
                    failure_detail = confirm_errors[-1][1]
                else:
                    failure_detail = "; ".join(
                        f"{provider}: {detail}"
                        for provider, detail in confirm_errors
                    ) or "没有可用确认模型"
                return confirmation_failed(failure_detail[:200], failed_provider)
            except Exception as exc:  # noqa: BLE001 - try configured fallback
                if isinstance(exc, (asyncio.TimeoutError, TimeoutError)):
                    detail = "模型超时"
                else:
                    detail = str(exc).strip() or type(exc).__name__
                # Provider adapters may include request URLs or credentials in
                # exception text. Keep the warning useful without echoing raw
                # transport details; records and logs must not retain secrets.
                detail = self._safe_ai_error(detail)
                errors.append(f"{current_provider_id}: {detail}")
                self.logger.debug(
                    "AI 群消息审核模型不可用：provider=%s error_type=%s detail=%s",
                    current_provider_id,
                    type(exc).__name__,
                    detail,
                )
        if time.monotonic() >= self._ai_warning_at:
            detail = "; ".join(errors) or "没有可用模型"
            self.logger.warning("AI 群消息审核失败，本条已放行：%s", detail)
            self._ai_warning_at = time.monotonic() + 300
        if result is not None:
            result.update({"decision": "ERROR", "reason": "; ".join(errors)[:200]})
        return False

    async def _recall_messages(
        self,
        api: QQGroupAPI,
        group_openid: str,
        message_ids: list[str],
    ) -> list[str]:
        failed = []
        requested = list(dict.fromkeys(message_ids))
        for message_id in requested:
            try:
                async with self._recall_lock:
                    wait = 0.11 - (time.monotonic() - self._last_recall_at)
                    if wait > 0:
                        await asyncio.sleep(wait)
                    try:
                        await api.recall_group_message(group_openid, message_id)
                    finally:
                        self._last_recall_at = time.monotonic()
            except QQAPIError as exc:
                if exc.err_code in {40064009, 40064010, 40064011}:
                    continue
                failed.append(message_id)
                self.logger.warning(
                    "撤回群消息失败：group=%s message=%s error=%s",
                    group_openid,
                    message_id,
                    exc,
                )
        self._moderation.forget_messages(
            group_openid,
            [message_id for message_id in requested if message_id not in failed],
        )
        return failed

    async def _warn_member(
        self,
        event: AstrMessageEvent,
        member_openid: str,
        reason: str,
        *,
        message_id: str = "",
    ) -> None:
        _, group_openid, _ = self._context(event)
        await self._send_group_notice(
            self._client(event),
            group_openid,
            reason,
            member_openid=member_openid,
            message_id=message_id,
        )

    def _member_list_matches(
        self,
        event: AstrMessageEvent,
        group_openid: str,
        member_openid: str,
        values: list[str],
    ) -> bool:
        if not values:
            return False
        candidates = {member_openid, str(self._author(event).get("union_openid") or "").strip()}
        if any(item.isdecimal() for item in values):
            candidates.add(self._uid_for_member(group_openid, member_openid))
        return bool(
            {candidate.casefold() for candidate in candidates if candidate}
            .intersection(value.casefold() for value in values)
        )

    async def _handle_member_blacklist(
        self,
        event: AstrMessageEvent,
        group_openid: str,
        member_openid: str,
        message_id: str,
        delivery_key: tuple[str, str, str, str],
        settings: dict[str, Any],
        *,
        global_match: bool,
        silent: bool = False,
    ) -> None:
        event.stop_event()
        # Claim this delivery before any network I/O, including failed removals.
        self._moderation.remember(delivery_key, True)
        self._moderation.break_repeat(group_openid)
        self._moderation.break_rate(group_openid, member_openid)
        self._forget_welcome_request(group_openid, member_openid)
        author = self._author(event)
        union = str(author.get("union_openid") or "").strip()
        api = self._api(event)
        options = self.management.settings
        kicked = ""
        if global_match:
            try:
                await self.management.learn_union(member_openid, union)
            except Exception as exc:
                self.logger.warning("补充黑名单联合身份失败：%s", exc)
            if options["kick_enabled"] and self._message_role(event) == "member":
                kicked = await self.management.remove(api, group_openid, [member_openid])
        recall = not global_match or options["recall_enabled"]
        messages = [message_id]
        if global_match and options["kick_enabled"]:
            messages = self.management.messages(group_openid, [member_openid], message_id)
        failed = await self._recall_messages(api, group_openid, messages) if recall else []
        reason = "成员命中全局群聊黑名单" if global_match else "成员命中本群黑名单"
        if recall:
            reason += "，消息撤回失败" if message_id in failed else "，消息已撤回"
            if len(messages) > 1:
                reason += f"（共 {len(messages)} 条，失败 {len(failed)} 条）"
        else:
            reason += "，已关闭撤回"
        if kicked:
            reason += f"。{kicked}"
        text = str(event.get_message_str() or "").strip()
        voice_text = self._voice_asr_text(event)
        if voice_text and voice_text.casefold() not in text.casefold():
            text = f"{text}\n[语音转文字]\n{voice_text}".strip()
        await self._record_uid_violation(
            self._uid_binding_members.get((group_openid, member_openid), ""),
            group_openid,
            member_openid,
            reason,
            content=text or ("[图片]" * len(self._image_urls(event)) or "[非文本消息]"),
            message_id=message_id,
            action_member_openid=member_openid,
            request={
                "username": author.get("member_nickname") or author.get("username"),
                "union_openid": union,
            },
            action=("recall_failed" if failed else "recall") if recall else (
                "kick" if kicked.startswith("已踢出") else "record_only"
            ),
        )
        if silent or not recall or message_id in failed:
            return
        reply = settings["global_blacklist_reply" if global_match else "blacklist_reply"]
        at_member = settings["global_blacklist_at" if global_match else "blacklist_at"]
        if reply or at_member:
            try:
                await self._send_group_notice(
                    self._client(event),
                    group_openid,
                    reply,
                    member_openid=member_openid if at_member or "{at_user}" in reply else "",
                    message_id=message_id,
                )
            except Exception as exc:
                self.logger.warning("发送黑名单提示失败：%s", exc)

    async def _reply_to_keyword(
        self,
        event: AstrMessageEvent,
        group_openid: str,
        message_id: str,
        text: str,
        entry: dict[str, Any] | None,
    ) -> bool:
        if not entry or str(entry.get("platform_id") or "") != str(
            event.get_platform_id()
        ):
            return False
        now = time.monotonic()
        previous_ready_at = self._keyword_reply_ready_at.get(group_openid, 0)
        if now < previous_ready_at:
            return False
        reply = keyword_reply_for_message(
            text,
            group_openid,
            (entry or {}).get("keyword_replies"),
            self.config.get("global_keyword_replies"),
        )
        if reply is None:
            return False
        policy = self._global_policy_for_group(group_openid)
        cooldown = self._bounded_int(
            self._policy_value(policy, "keyword_reply_cooldown_seconds"), 0, 0, 3_600
        )
        reservation = time.monotonic() + cooldown
        if cooldown:
            self._keyword_reply_ready_at[group_openid] = reservation
        try:
            client = self._client(event)
            sent = await self._send_group_notice(
                client,
                group_openid,
                reply,
                member_openid=self._context(event)[2] if "{at_user}" in reply else "",
                message_id=message_id,
                policy_auto_recall=False,
            )
        except Exception as exc:  # noqa: BLE001 - reply failures must not block chat
            self.logger.warning(
                "发送关键词回复失败：group=%s error=%s", group_openid, exc
            )
            if (
                cooldown
                and self._keyword_reply_ready_at.get(group_openid) == reservation
            ):
                if previous_ready_at:
                    self._keyword_reply_ready_at[group_openid] = previous_ready_at
                else:
                    self._keyword_reply_ready_at.pop(group_openid, None)
            return False
        if cooldown:
            self._keyword_reply_ready_at[group_openid] = time.monotonic() + cooldown
        else:
            self._keyword_reply_ready_at.pop(group_openid, None)
        recall = self._bounded_int(
            self._policy_value(policy, "keyword_reply_recall_seconds"), 0, 0, 120
        )
        sent_id = str(
            sent.get("id") if isinstance(sent, dict) else getattr(sent, "id", "") or ""
        )
        if recall and sent_id:
            self._schedule_recall(
                client,
                group_openid,
                sent_id,
                recall,
                "keyword-reply",
            )
        elif recall:
            self.logger.warning(
                "QQ 未返回关键词回复消息 ID，无法自动撤回：group=%s",
                group_openid,
            )
        if hasattr(event, "stop_event"):
            event.stop_event()
        return True

    @filter.platform_adapter_type(QQ_PLATFORM_TYPES)
    @filter.event_message_type(
        filter.EventMessageType.GROUP_MESSAGE, priority=sys.maxsize + 1
    )
    async def block_ai_input(self, event: AstrMessageEvent) -> None:
        # Run before AstrBot's group-history recorder (sys.maxsize - 2), so
        # blocked content cannot later reach the model through chat history.
        group_openid = str(event.get_group_id() or "")
        if not group_openid:
            return
        # A stricter AstrBot permission may have excluded the matched handler.
        # Don't turn a denied command into a keyword or AI conversation.
        match = getattr(event, "_qqgroup_admin_match", None)
        if match and self.native_commands[match[0]].handler_md not in event.get_extra(
            "activated_handlers", []
        ):
            event.should_call_llm(True)
            event.stop_event()
            await self._audit_group_message_impl(event, blacklist_only=True, silent=True)
            return
        entry = self._group_config(group_openid)
        if not entry or str(entry.get("platform_id") or "") != str(
            event.get_platform_id()
        ):
            return
        policy = self._global_policy_for_group(group_openid)
        if not self._policy_value(policy, "global_ai_input_block_enabled"):
            return
        keywords = parse_keywords(
            str(self._policy_value(policy, "global_ai_input_block_keywords") or "")
        )
        if not keywords:
            return
        raw = event.message_obj.raw_message
        raw_text = getattr(raw, "content", "") or self._raw_data(event).get(
            "content", ""
        )
        text = "\n".join(
            (
                str(event.get_message_str() or ""),
                str(raw_text),
                self._voice_asr_text(event),
            )
        )
        if matched_keyword(text, keywords):
            event.stop_event()
            # A silent AI filter must not hide a blocked sender from group moderation.
            if (self.management.records or policy.get("global_member_blacklist")
                    or entry.get("member_blacklist")):
                await self._audit_group_message_impl(
                    event,
                    blacklist_only=True,
                    silent=bool(self.commands.current.match(event.get_message_str() or "")),
                )

    @filter.platform_adapter_type(QQ_PLATFORM_TYPES)
    @filter.event_message_type(filter.EventMessageType.GROUP_MESSAGE, priority=1000)
    async def audit_group_message(self, event: AstrMessageEvent) -> None:
        try:
            await self.track_core_group_reply_recall(event)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - moderation must fail open
            self.logger.debug("安装消息发送包装器失败，不影响群消息审核：%s", exc)
        try:
            await self._audit_group_message_impl(event)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - moderation must fail open
            self.logger.warning("群消息审核失败，本条已放行：%s", exc)

    async def _audit_group_message_impl(
        self, event: AstrMessageEvent, *, blacklist_only: bool = False, silent: bool = False
    ) -> None:
        try:
            raw, group_openid, member_openid = self._context(event)
        except ValueError:
            return
        raw_data = self._raw_data(event)
        message_id = str(getattr(event.message_obj, "message_id", "") or raw_data.get("id") or "")
        if not message_id:
            return
        author = self._author(event)
        if author.get("bot") is True:
            return
        msg_seq = str(getattr(raw, "msg_seq", "") or raw_data.get("msg_seq") or "")
        delivery_key = (
            str(event.get_platform_id()),
            group_openid,
            message_id,
            msg_seq,
        )
        duplicate = self._moderation.duplicate(delivery_key)
        if duplicate is not None:
            if hasattr(event, "stop_event"):
                event.stop_event()
            return
        entry = self._group_config(group_openid)
        bound = bool(entry and entry.get("platform_id") == event.get_platform_id())
        if entry and entry.get("platform_id") and not bound:
            return
        role = self._message_role(event)
        settings = self._moderation_settings(entry)
        admin_exempt = settings["exempt_admins"] and role in GROUP_ADMIN_ROLES
        if bound:
            self.management.observe(group_openid, member_openid, author, spoken=True)
        if bound and not admin_exempt:
            global_match = bool(self.management.match(
                group_openid, member_openid, str(author.get("union_openid") or "")
            )) or self._member_list_matches(
                event, group_openid, member_openid, settings["global_member_blacklist"]
            )
            if global_match or self._member_list_matches(
                event, group_openid, member_openid, settings["member_blacklist"]
            ):
                await self._handle_member_blacklist(
                    event, group_openid, member_openid, message_id, delivery_key,
                    settings, global_match=global_match, silent=silent,
                )
                return
        if blacklist_only:
            return
        # A normal member-add event is not exposed by the current QQ adapter.
        # Complete welcomes for approvals observed outside the plugin on the
        # member's first message, with an in-memory one-shot guard.
        if self._welcome_request_for_member(group_openid, member_openid) is not None:
            raw_author = getattr(raw, "author", None)
            username = str(getattr(raw_author, "username", "") or "").strip()
            if not username and isinstance(author, dict):
                username = str(author.get("username") or "").strip()
            try:
                await self._send_pending_welcome(
                    self._client(event),
                    group_openid,
                    member_openid,
                    username=username,
                )
            except Exception as exc:  # noqa: BLE001 - welcome is best effort
                self.logger.warning(
                    "补发入群欢迎消息失败：group=%s member=%s error=%s",
                    group_openid,
                    member_openid,
                    exc,
                )
        text = str(event.get_message_str() or "").strip()
        if not bool(getattr(event, "is_at_or_wake_command", False)):
            self._moderation.record_message(
                group_openid,
                member_openid,
                message_id,
                role,
            )

        local_review_enabled = settings["enabled"]
        global_ai_enabled = bool(
            entry and entry.get("platform_id") and settings["ai_enabled"]
        )
        global_keyword_enabled = bool(
            entry
            and entry.get("platform_id")
            and settings["global_keywords"]
        )
        global_image_keyword_enabled = bool(
            entry
            and entry.get("platform_id")
            and settings["image_ocr_enabled"]
            and settings["global_image_keywords"]
        )
        global_image_spam_enabled = bool(
            entry and entry.get("platform_id") and settings["image_enabled"]
        )
        global_repeat_enabled = bool(
            entry and entry.get("platform_id") and settings["repeat_enabled"]
        )
        global_rate_enabled = bool(
            entry and entry.get("platform_id") and settings["rate_enabled"]
        )
        member_whitelisted = (
            self._member_list_matches(
                event,
                group_openid,
                member_openid,
                settings["global_member_whitelist"],
            )
            or self._member_list_matches(
                event,
                group_openid,
                member_openid,
                settings["member_whitelist"],
            )
        )
        # Trusted lists are evaluated before the suspicious-member challenge.
        # A blacklist still wins over a whitelist above; an explicitly trusted
        # member can therefore recover from a stale challenge without needing
        # to solve it first.
        suspicious_key = self._member_state_key(group_openid, member_openid)
        if (
            suspicious_key in self._suspicious_members
            and not admin_exempt
            and not member_whitelisted
        ):
            self._moderation.break_repeat(group_openid)
            self._moderation.break_rate(group_openid, member_openid)
            if await self._consume_verification_answer(
                self._client(event),
                group_openid,
                member_openid,
                text,
            ):
                if hasattr(event, "stop_event"):
                    event.stop_event()
                self._moderation.remember(delivery_key, True)
                return
            if hasattr(event, "stop_event"):
                event.stop_event()
            try:
                self._cleanup_tokens()
                if not any(
                    data[0] > time.monotonic()
                    and
                    data[1:3] == (group_openid, member_openid)
                    for data in self._verification_tokens.values()
                ):
                    await self._send_verification_challenge(
                        self._client(event),
                        group_openid,
                        member_openid,
                        message_id=message_id,
                    )
            except Exception as exc:  # noqa: BLE001 - QQ keyboard boundary
                self.logger.warning("发送真人验证按钮失败：%s", exc)
            failed = await self._recall_messages(
                self._api(event), group_openid, [message_id]
            )
            if not failed:
                self._moderation.remember(delivery_key, True)
            return
        voice_text = self._voice_asr_text(event)
        if voice_text and voice_text.casefold() not in text.casefold():
            text = f"{text}\n[语音转文字]\n{voice_text}".strip()
        if (
            (
                not local_review_enabled
                and not global_ai_enabled
                and not global_keyword_enabled
                and not global_image_keyword_enabled
                and not global_image_spam_enabled
                and not global_repeat_enabled
                and not global_rate_enabled
            )
            or admin_exempt
            or member_whitelisted
        ):
            self._moderation.break_repeat(group_openid)
            self._moderation.break_rate(group_openid, member_openid)
            if global_image_spam_enabled:
                self._moderation.break_image_chain(group_openid, member_openid)
            await self._reply_to_keyword(event, group_openid, message_id, text, entry)
            self._moderation.remember(delivery_key, False)
            return
        if not local_review_enabled and not global_repeat_enabled:
            self._moderation.break_repeat(group_openid)
        if not local_review_enabled and not global_image_spam_enabled:
            self._moderation.break_image_chain(group_openid, member_openid)
        if not global_rate_enabled:
            self._moderation.break_rate(group_openid, member_openid)

        images = self._image_urls(event)
        image_count, pure_image_count = self._image_like_counts(event, text, images)
        reason = ""
        warn_text = ""
        warn_at_member = True
        ai_review: dict[str, Any] = {}
        ai_record_only = False
        recall_ids: list[str] = []
        ocr_text = ""
        if global_image_spam_enabled and image_count == 0:
            self._moderation.break_image_chain(group_openid, member_openid)
        if global_keyword_enabled and matched_keyword(
            text, settings["global_keywords"]
        ):
            reason = "消息命中全局禁止关键词，已撤回。"
            warn_text = settings["global_keyword_reply"]
            warn_at_member = settings["global_keyword_at"]
        elif local_review_enabled and matched_keyword(text, settings["keywords"]):
            reason = "消息命中本群禁止关键词，已撤回。"
            warn_text = settings["keyword_reply"]
            warn_at_member = settings["keyword_at"]
        elif (
            image_count
            and settings["image_ocr_enabled"]
            and (
                global_image_keyword_enabled
                or (
                    local_review_enabled
                    and settings["image_keyword_enabled"]
                    and settings["image_keywords"]
                )
            )
        ):
            ocr_text = embedded_image_text(event)
            embedded_match = matched_keyword(
                ocr_text, settings["global_image_keywords"]
            ) or (
                settings["image_keyword_enabled"]
                and matched_keyword(ocr_text, settings["image_keywords"])
            )
            if not embedded_match:
                ocr_text = await self._image_ocr_text(
                    event,
                    images,
                    settings["image_ocr_provider_id"],
                    settings["image_ocr_timeout"],
                    settings["image_ocr_max_images"],
                )
            if matched_keyword(ocr_text, settings["global_image_keywords"]):
                reason = "图片文字命中全局禁止关键词，已撤回。"
                warn_text = settings["global_image_reply"]
                warn_at_member = settings["global_image_at"]
            elif settings["image_keyword_enabled"] and matched_keyword(
                ocr_text, settings["image_keywords"]
            ):
                reason = "图片文字命中本群禁止关键词，已撤回。"
                warn_text = settings["image_keyword_reply"]
                warn_at_member = settings["image_keyword_at"]
        if global_rate_enabled:
            if reason or bool(getattr(event, "is_at_or_wake_command", False)):
                self._moderation.break_rate(group_openid, member_openid)
            else:
                rate_ids = self._moderation.add_rate(
                    group_openid,
                    member_openid,
                    message_id,
                    threshold=settings["rate_count"],
                    window=settings["rate_window"],
                    recall_limit=settings["rate_recall_count"],
                )
                if rate_ids:
                    reason = "消息发送过于频繁，相关消息已撤回。"
                    warn_text = settings["rate_reply"]
                    warn_at_member = settings["rate_at"]
                    recall_ids = rate_ids
                    self._moderation.break_image_chain(group_openid, member_openid)
                    self._moderation.break_repeat(group_openid)
        if not reason and global_image_spam_enabled:
            image_recall_ids = self._moderation.add_images(
                group_openid,
                member_openid,
                message_id,
                image_count,
                threshold=settings["image_count"],
                window=settings["image_window"],
                recall_limit=settings["image_recall_count"],
            )
            group_recall_ids = self._moderation.add_group_images(
                group_openid,
                member_openid,
                message_id,
                pure_image_count,
                threshold=settings["image_count"],
                min_members=settings["image_group_min_members"],
                window=settings["image_window"],
                recall_limit=settings["image_recall_count"],
            )
            recall_ids = list(dict.fromkeys(image_recall_ids + group_recall_ids))
            if group_recall_ids:
                reason = "检测到多人连续发送图片或表情，相关消息已撤回。"
            elif image_recall_ids:
                reason = "短时间连续发送图片或表情，相关消息已撤回。"
            if group_recall_ids or image_recall_ids:
                warn_text = settings["image_spam_reply"]
                warn_at_member = settings["image_spam_at"]
        if (
            reason
            and not recall_ids
            and global_image_spam_enabled
        ):
            self._moderation.break_image_chain(group_openid, member_openid)

        repeat_members: list[str] = []
        if reason:
            self._moderation.break_repeat(group_openid)
        elif global_repeat_enabled:
            signature = "" if pure_image_count else normalize_message(text)
            repeat_members = self._moderation.add_repeat(
                group_openid,
                signature,
                member_openid,
                role,
                message_id,
                threshold=settings["repeat_count"],
                window=settings["repeat_window"],
            )
            if repeat_members:
                reason = "检测到集中复读，已随机禁言一名参与者。"
                warn_text = settings["repeat_reply"]
                warn_at_member = settings["repeat_at"]
                recall_ids = (
                    self._moderation.consume_repeat_message_ids(group_openid)
                    or [message_id]
                )
        else:
            self._moderation.break_repeat(group_openid)
        if (
            not reason
            and global_ai_enabled
            and await self._ai_blocks_message(
                event,
                text,
                images,
                settings["ai_provider_id"],
                settings["ai_fallback_provider_ids"],
                settings["ai_timeout"],
                settings["ai_images_enabled"],
                settings["ai_block_threshold"],
                settings["ai_confirm_provider_id"],
                result=ai_review,
                confirm_fallback_provider_ids=settings[
                    "ai_confirm_fallback_provider_ids"
                ],
            )
        ):
            ai_record_only = settings["ai_action"] == "record_only" or bool(
                ai_review.get("confirmation_failed")
            )
            reason = (
                "消息命中 AI 内容审核，二次确认失败，仅记录未撤回。"
                if ai_review.get("confirmation_failed")
                else "消息命中 AI 内容审核，仅记录未撤回。"
                if ai_record_only
                else "消息未通过 AI 内容审核，已撤回。"
            )
            warn_text = settings["ai_reply"]
            warn_at_member = settings["ai_at"]

        if not reason:
            await self._reply_to_keyword(event, group_openid, message_id, text, entry)
            self._moderation.remember(delivery_key, False)
            return
        if not ai_record_only and hasattr(event, "stop_event"):
            event.stop_event()
        target_member = member_openid
        if repeat_members:
            target_member = secrets.choice(repeat_members)
            duration = (
                secrets.randbelow(
                    settings["repeat_mute_max"] - settings["repeat_mute_min"] + 1
                )
                + settings["repeat_mute_min"]
            )
            try:
                await self._api(event).set_member_mutes(
                    group_openid,
                    [
                        {
                            "op": "add",
                            "member_openid": target_member,
                            "mute_expire_at": future_rfc3339(
                                parse_duration(str(duration))
                            ),
                        }
                    ],
                )
            except (QQAPIError, ValueError) as exc:
                self.logger.warning("复读随机禁言失败：%s", exc)
                reason = "检测到集中复读，相关消息已撤回；随机禁言失败。"
                warn_text = ""
                warn_at_member = False
            else:
                reason = f"参与集中复读，已随机禁言 {duration} 秒。"
                if "{duration}" in warn_text:
                    warn_text = warn_text.replace("{duration}", str(duration))
        uid = self._uid_for_member(group_openid, member_openid)
        self.logger.info(
            "已处理违规群消息：group=%s member=%s uid=%s reason=%s",
            group_openid,
            target_member,
            uid or "-",
            reason,
        )
        author = getattr(event.message_obj.raw_message, "author", None)
        raw_author = raw_data.get("author")
        raw_author = raw_author if isinstance(raw_author, dict) else {}
        violation_content = (text or ("[图片]" * max(1, len(images)))) + (
            f"\n[图片文字]\n{ocr_text[:2000]}" if ocr_text else ""
        )
        violation_request = {
            "username": str(getattr(author, "username", "") or "")
            or str(raw_author.get("username") or ""),
            "union_openid": str(getattr(author, "union_openid", "") or "")
            or str(raw_author.get("union_openid") or ""),
        }
        if ai_record_only:
            await self._record_uid_violation(
                uid,
                group_openid,
                member_openid,
                reason,
                content=violation_content,
                message_id=message_id,
                action_member_openid=target_member,
                action="record_only",
                ai_review=ai_review,
                request=violation_request,
            )
            await self._reply_to_keyword(event, group_openid, message_id, text, entry)
            self._moderation.remember(delivery_key, False)
            return
        try:
            if warn_text or warn_at_member:
                await self._send_group_notice(
                    self._client(event),
                    group_openid,
                    warn_text,
                    member_openid=(
                        target_member
                        if warn_at_member or "{at_user}" in (warn_text or "")
                        else ""
                    ),
                    message_id=message_id,
                )
        except Exception as exc:  # noqa: BLE001 - warning should not reopen event
            self.logger.warning("发送群消息审核警告失败：%s", exc)
        failed = await self._recall_messages(
            self._api(event), group_openid, recall_ids or [message_id]
        )
        record_reason = (
            reason.replace("已撤回", "撤回失败")
            if failed and "已撤回" in reason
            else f"{reason}（消息撤回失败）"
            if failed
            else reason
        )
        await self._record_uid_violation(
            uid,
            group_openid,
            member_openid,
            record_reason,
            content=violation_content,
            message_id=message_id,
            action_member_openid=target_member,
            action="recall_failed" if failed else "recall",
            ai_review=ai_review,
            request=violation_request,
        )
        if not failed:
            self._moderation.remember(delivery_key, True)

    def _save_group_config(
        self,
        entry: dict[str, Any],
        strategy_id: str,
        users: list[str],
    ) -> None:
        value = ",".join(users)
        entry["managed_strategy_id"] = strategy_id
        entry["applied_whitelist"] = value
        self._save_config()

    def _record_whitelist_change(
        self,
        group_openid: str,
        strategy_id: str,
        *,
        add: list[str] | None = None,
        remove: list[str] | None = None,
    ) -> None:
        entry = self._group_config(group_openid)
        if entry is None:
            return
        removed = set(remove or [])

        def changed(users: list[str]) -> list[str]:
            users = [user for user in users if user not in removed]
            known = set(users)
            for user in add or []:
                if user not in known:
                    users.append(user)
                    known.add(user)
            return users

        desired = changed(
            parse_qq_number_text(str(entry.get("whitelist_qq_numbers") or ""))
        )
        applied = changed(
            parse_qq_number_text(str(entry.get("applied_whitelist") or ""))
        )
        entry["whitelist_qq_numbers"] = ",".join(desired)
        entry["enabled"] = True
        entry["managed_strategy_id"] = strategy_id
        entry["applied_whitelist"] = ",".join(applied)
        self._save_config()

    def _clear_group_config(self, group_openid: str) -> None:
        entry = self._group_config(group_openid)
        if entry is None:
            return
        entry["enabled"] = False
        entry["managed_strategy_id"] = ""
        entry["applied_whitelist"] = ""
        self._save_config()

    def _results(self, event: AstrMessageEvent, text: str):
        for chunk in split_message(text):
            yield event.plain_result(chunk)

    @staticmethod
    def _plain_text(value: Any, limit: int = 160) -> str:
        return " ".join(str(value or "-").split())[:limit]

    @staticmethod
    def _markdown_text(value: Any, limit: int = 160) -> str:
        text = " ".join(str(value or "-").split())[:limit]
        for char in "\\`*_{}[]()#+-.!|<>":
            text = text.replace(char, f"\\{char}")
        return text

    @guarded
    async def help_command(self, event: AstrMessageEvent):
        """显示当前已保存的指令名称和用法。"""
        self._context(event)
        options = self.commands.current
        lines = ["QQ 群管指令（群主和管理员可直接发送，/ 可省略）"]
        lines.extend(options.help_line(key) for key in COMMANDS if options.enabled(key))
        yield event.plain_result("\n".join(lines))

    @classmethod
    def _command_group(cls, event: AstrMessageEvent) -> str:
        # QQ guild channels share the GROUP_MESSAGE event type.
        raw = event.message_obj.raw_message
        return str(
            getattr(raw, "group_openid", "")
            or cls._raw_data(event).get("group_openid")
            or ""
        )

    async def manage_command(self, event: AstrMessageEvent, expected_key: str = ""):
        """Handle QQ group commands before history, keywords and default AI replies."""
        options = self.commands.current
        match = options.match(event.get_message_str() or "")
        if not match or (expected_key and match[0] != expected_key):
            return
        raw = event.message_obj.raw_message
        data = self._raw_data(event)
        group = self._command_group(event)
        if not group:
            return
        key, args = match
        prevent_llm = getattr(event, "should_call_llm", None)
        if callable(prevent_llm):
            prevent_llm(True)
        try:
            author = self._author(event)
            member = str(author.get("member_openid") or "")
            if not member or author.get("bot"):
                return
            if self._message_role(event) not in GROUP_ADMIN_ROLES:
                # Command-looking text must not exempt a blocked sender from
                # moderation, but it must never trigger a notice or a command.
                await self._audit_group_message_impl(
                    event, blacklist_only=True, silent=True
                )
                return
            entry = self._group_config(group)
            if (
                entry
                and entry.get("platform_id")
                and entry["platform_id"] != event.get_platform_id()
            ):
                return
            message_id = str(
                getattr(event.message_obj, "message_id", "") or data.get("id") or ""
            )
            if message_id:
                seq = str(getattr(raw, "msg_seq", "") or data.get("msg_seq") or "")
                delivery = (str(event.get_platform_id()), group, message_id, seq)
                if self._moderation.duplicate(delivery) is not None:
                    return
                self._moderation.remember(delivery, True)
            if entry and entry.get("platform_id"):
                self.management.observe(group, member, author, spoken=True)
            self._moderation.break_rate(group, member)
            self._moderation.break_repeat(group)
            original_delay, reply_delay = options.delays(key)
            event._qqgroup_admin_reply_delay = reply_delay
            await self.track_core_group_reply_recall(event)
            if original_delay and message_id:
                try:
                    self._schedule_recall(
                        self._client(event), group, message_id, original_delay, "command"
                    )
                except RuntimeError as exc:
                    self.logger.warning("未能安排指令撤回：%s", exc)
            command = COMMANDS[key]
            if command.handler:
                handler = getattr(self, command.handler)
                params = self._command_arguments(event, key, args)
                results = handler(event, *params)
            else:
                results = self._manage_action(event, group, key, options.name(key), args)
            async for result in results:
                yield result
        except (QQAPIError, TypeError, ValueError, RuntimeError) as exc:
            if self._message_role(event) in GROUP_ADMIN_ROLES:
                yield event.plain_result(f"操作失败：{exc}")
            else:
                self.logger.warning("静默检查群管指令时出错：%s", exc)
        finally:
            # Stopping before yielding would suppress the administrator's result.
            event.stop_event()

    def _command_arguments(
        self, event: AstrMessageEvent, key: str, args: str
    ) -> list[str]:
        if key in {"review_sync", "review_close"} and args == "确认":
            return []
        if key == "send_file" and args:
            return args.split(maxsplit=1)
        if key in {"review_enable", "review_add", "review_remove"} and args:
            return [args]
        fields = args.split()
        if key in {"mute", "unmute", "member_records", "recall"}:
            # Some adapters represent @ only in the mentions array.
            if not args.startswith(("@", "<@")):
                mentions = self._raw_data(event).get("mentions") or getattr(
                    event.message_obj.raw_message, "mentions", None
                )
                if any(
                    not (item.get("bot") or item.get("is_you"))
                    if isinstance(item, dict)
                    else not (getattr(item, "bot", False) or getattr(item, "is_you", False))
                    for item in mentions or []
                ):
                    fields.insert(0, "@")
            limits = {
                "mute": (2, 2),
                "unmute": (1, 1),
                "member_records": (1, 2),
                "recall": (0, 2),
            }
            low, high = limits[key]
        elif key == "joins":
            low, high = 0, 1
        elif not COMMANDS[key].usage:
            low, high = 0, 0
        else:
            low, high = 1, 1
        if not low <= len(fields) <= high:
            raise ValueError(f"用法：{self.commands.current.help_line(key)}")
        return fields

    async def _manage_action(
        self, event: AstrMessageEvent, group: str, action: str, name: str, args: str
    ):
        payload = {"action": action}
        if action == "settings" and not args:
            options = self.management.settings
            yield event.plain_result(
                f"全局拉黑会立即尝试踢出当前群成员。后续发言自动踢出：{'开' if options['kick_enabled'] else '关'}，"
                f"联动撤回：{'开' if options['recall_enabled'] else '关'}，"
                f"每人最多 {options['recall_count']} 条。\n"
                f"用法：/{name} 开 关 5（发言踢出、撤回、每人条数，适用于全部已绑定群）"
            )
            return
        if action in {"members", "recent", "announcements", "global_list", "blacklist"}:
            payload["cursor"] = args
        else:
            if action not in {"member", "at_all"}:
                args = re.sub(r"(?:^|\s+)确认$", "", args)
            if action == "settings":
                options = re.fullmatch(r"(开|关)\s+(开|关)\s+([0-9]{1,2})", args)
                if not options:
                    raise ValueError(f"用法：/{name} 开 关 5（发言踢出、撤回、每人条数）")
                payload.update(kick_enabled=options[1] == "开", recall_enabled=options[2] == "开",
                               recall_count=int(options[3]))
            elif action == "at_all":
                payload["content"] = args
            else:
                if not args or args.startswith(("@", "<@")):
                    if len(args.split()) > 1:
                        raise ValueError(f"用法：/{name} @成员")
                    members = [self._target_member(event, "@")]
                else:
                    members = parse_openids(args, max_items=20)
                payload["member_openids"] = members
        data = await self.management.run(group, payload, event=event)
        if "message" in data:
            if action != "at_all":
                yield event.plain_result(data["message"])
            else:
                event.stop_event()
            return
        rows = [data] if action == "member" else (
            data.get("members") or data.get("users") or data.get("announces") or []
        )
        lines = [f"{name}（{len(rows)} 条）"]
        for row in rows:
            if action == "announcements":
                label = "入群须知" if row.get("type") == "instruction" else "公告"
                lines.append(f"{label} · {self._plain_text(row.get('content'), 240)}")
            else:
                role = {"member": "成员", "admin": "管理员", "owner": "群主"}.get(row.get("member_role"), "")
                nick = row.get("member_nickname") or row.get("username")
                lines.append(f"{self._plain_text(nick, 24)} {role} {row.get('member_openid', '')}")
        if data.get("next_cursor"):
            lines.append(f"下一页：/{name} {data['next_cursor']}")
        for result in self._results(event, self._without_qq_mentions("\n".join(lines))):
            yield result

    @guarded
    async def group_info(self, event: AstrMessageEvent):
        """查询当前群基本信息。"""
        _, group_openid, member_openid = self._context(event)
        try:
            data = await self._api(event).get_group_info(group_openid)
        except (QQAPIError, RuntimeError) as exc:
            yield event.plain_result(
                "\n".join(
                    [
                        f"群 OpenID：{group_openid}",
                        f"你的成员 OpenID：{member_openid}",
                        f"群资料查询失败：{exc}",
                    ]
                )
            )
            return
        yield event.plain_result(
            "\n".join(
                [
                    f"群名称：{self._value(data.get('group_name'))}",
                    f"群主 OpenID：{self._value(data.get('owner_openid'))}",
                    f"群 OpenID：{group_openid}",
                    f"你的成员 OpenID：{member_openid}",
                    f"简介：{self._value(data.get('group_finger_memo'))}",
                    f"分类：{self._value(data.get('group_class_text'))}",
                    f"标签：{self._list(data.get('group_tags'))}",
                    f"成员数：{self._value(data.get('group_member_num'))}",
                ]
            )
        )

    @guarded
    async def member_records(
        self,
        event: AstrMessageEvent,
        member_openid: str,
        count: str = "5",
    ):
        """查询当前群成员的 UID 绑定、验证状态和最近违规内容。"""

        _, group_openid, _ = self._context(event)
        member = self._target_member(event, member_openid)
        value = str(count or "5").strip()
        if not value.isdigit() or not 1 <= int(value) <= 10:
            raise ValueError("记录数量必须是 1-10 的整数")
        limit = int(value)
        records = [
            record
            for record in reversed(self._violation_records)
            if str(record.get("group_openid") or "") == group_openid
            and str(record.get("member_openid") or "") == member
        ]
        uid = self._uid_for_member(group_openid, member)
        suspicious = self._suspicious_members.get(
            self._member_state_key(group_openid, member)
        )
        username = str(
            (suspicious or {}).get("username")
            or next(
                (record.get("username") for record in records if record.get("username")),
                "",
            )
            or (self._uid_bindings.get(uid) or {}).get("username")
            or "-"
        )
        lines = [
            f"成员：{self._plain_text(username, 120)}",
            f"成员 OpenID：{member}",
            f"B 站 UID：{uid or '-'}",
            f"真人验证：{'待验证' if suspicious else '正常'}",
            f"当前群违规记录：{len(records)} 条",
        ]
        review_statuses = {
            "pending": "待复核",
            "confirmed": "确认违规",
            "false_positive": "误判",
        }
        actions = {"record_only": "仅记录", "recall": "已撤回", "mute": "已禁言", "kick": "已踢出"}
        for index, record in enumerate(records[:limit], 1):
            try:
                timestamp = int(record.get("created_at") or 0)
                created_at = (
                    time.strftime("%m-%d %H:%M", time.localtime(timestamp))
                    if timestamp > 0
                    else "-"
                )
            except (OSError, OverflowError, TypeError, ValueError):
                created_at = "-"
            reason = self._plain_text(record.get("reason") or record.get("rule"), 100)
            content = self._plain_text(record.get("content"), 160)
            status = review_statuses.get(
                str(record.get("review_status") or "pending"), "待复核"
            )
            action = actions.get(
                str(record.get("action") or ""),
                self._plain_text(record.get("action"), 30),
            )
            lines.append(
                f"{index}. {created_at} [{status}/{action}] {reason}\n   内容：{content}"
            )
        if not records:
            lines.append("最近记录：暂无")
        for result in self._results(event, "\n".join(lines)):
            yield result

    @guarded
    async def upload_group_file(
        self,
        event: AstrMessageEvent,
        url: str,
        file_name: str = "",
    ):
        """Send a public URL as a QQ official rich-media group message."""

        _, group_openid, _ = self._context(event)
        await self._api(event).upload_group_file(
            group_openid,
            url,
            file_name=file_name,
        )
        labels = {1: "图片", 2: "视频", 3: "语音", 4: "文件"}
        kind = labels[infer_group_file_type(url, file_name)]
        yield event.plain_result(f"群{kind}已发送。")

    @guarded
    async def sync_command_panel(self, event: AstrMessageEvent):
        """创建或更新由本插件管理的 QQ 原生群指令面板。"""
        self._context(event)
        yield event.plain_result(await self._sync_command_panel(self._api(event)))

    async def _sync_command_panel(self, api: QQGroupAPI) -> str:
        async with self._command_panel_lock:
            panel = copy.deepcopy(COMMAND_PANEL)
            for item in panel["items"]:
                key = DEFAULT_NAMES[item["name"].removeprefix("/")]
                item["name"] = "/" + self.commands.current.name(key)
            records = []
            cursor = ""
            seen_cursors = {""}
            while True:
                data = (
                    await api.list_group_panels(cursor=cursor)
                    if cursor
                    else await api.list_group_panels()
                )
                page_records = data.get("records") if isinstance(data, dict) else None
                if not isinstance(page_records, list):
                    raise TypeError("QQ API 未返回有效的指令面板列表")
                records.extend(page_records)
                raw_next_cursor = data.get("next_cursor")
                if raw_next_cursor is None:
                    next_cursor = ""
                elif isinstance(raw_next_cursor, str):
                    next_cursor = raw_next_cursor.strip()
                else:
                    raise TypeError("QQ API 返回了无效的指令面板分页游标")
                is_end = data.get("is_end")
                if is_end is False and not next_cursor:
                    raise RuntimeError("QQ API 指令面板分页游标缺失")
                if is_end is True or not next_cursor:
                    break
                if next_cursor in seen_cursors:
                    raise RuntimeError("QQ API 指令面板分页游标重复")
                seen_cursors.add(next_cursor)
                cursor = next_cursor
            managed = [
                record
                for record in records
                if isinstance(record, dict)
                and isinstance(record.get("panel"), dict)
                and record["panel"].get("remark") == COMMAND_PANEL_REMARK
            ]
            if len(managed) > 1:
                raise RuntimeError(
                    "检测到多个由本插件管理的指令面板，请先在 QQ 开放平台清理"
                )
            if managed:
                if managed[0].get("target_type") != "all":
                    raise RuntimeError(
                        "插件指令面板已改为指定群范围，请先在 QQ 开放平台清理"
                    )
                panel_id = str(managed[0].get("panel_id") or "").strip()
                if not panel_id:
                    raise RuntimeError("QQ API 未返回指令面板 ID")
                await api.update_panel(panel_id, panel)
                action = "更新"
            else:
                await api.create_group_panel(panel)
                action = "创建"
        return f"已{action} QQ 原生群指令面板，共 {len(COMMAND_PANEL['items'])} 条命令。"

    @guarded
    async def review_settings(self, event: AstrMessageEvent):
        """发送仅 QQ 群主或管理员可操作的审核设置按钮。"""
        _, group_openid, _ = self._context(event)
        policy = self._global_policy_for_group(group_openid)
        if not bool(self._policy_value(policy, "settings_command_enabled")):
            if hasattr(event, "stop_event"):
                event.stop_event()
            return
        client = self._client(event)
        info = await QQGroupAPI(client).get_group_info(group_openid)
        group_name = str(info.get("group_name") or "").strip()
        if not group_name:
            yield event.plain_result("操作失败：QQ API 未返回群名称")
            return
        token = self._settings_token(
            group_openid,
            str(event.get_platform_id()),
            group_name,
        )

        text, rows = self._settings_home_payload(group_openid, token, group_name)
        auto_recall = bool(
            self._policy_value(policy, "settings_panel_auto_recall")
        )
        recall_hint = (
            f"{SETTINGS_MESSAGE_TTL} 秒后自动撤回。"
            if auto_recall
            else "面板不会自动撤回。"
        )
        kwargs = {
            "group_openid": group_openid,
            "msg_type": 2,
            "markdown": {"content": f"{text}\n{recall_hint}"},
            "keyboard": {"content": {"rows": rows}},
        }
        message_id = str(getattr(event.message_obj, "message_id", "") or "")
        if message_id:
            kwargs["msg_id"] = message_id
        try:
            sent = await client.api.post_group_message(**kwargs)
        except Exception as exc:
            detail = self._plain_text(exc, 240)
            self.logger.warning("发送审核设置按钮失败：%s", exc)
            raise RuntimeError(
                "发送审核设置按钮失败；请确认 Markdown 和自定义按钮权限"
                f"（QQ 返回：{detail}）"
            ) from exc
        raw_sent_id = (
            sent.get("id") if isinstance(sent, dict) else getattr(sent, "id", "")
        )
        sent_id = str(raw_sent_id or "")
        if sent_id and auto_recall:
            self._schedule_settings_recall(client, group_openid, sent_id)
        elif not sent_id and auto_recall:
            self.logger.warning("QQ 未返回审核设置消息 ID，无法自动撤回")
        if hasattr(event, "stop_event"):
            event.stop_event()

    @staticmethod
    def _settings_button(
        token: str,
        button_id: str,
        label: str,
        action: str,
        style: int,
    ) -> dict[str, Any]:
        return {
            "id": button_id,
            "render_data": {
                "label": label,
                "visited_label": label,
                "style": style,
            },
            "action": {
                "type": 1,
                "permission": {"type": 1},
                "data": f"qqgs:{token}:{action}",
                "unsupport_tips": "当前 QQ 版本不支持设置按钮",
            },
        }

    def _settings_home_payload(
        self,
        group_openid: str,
        token: str,
        group_name: str,
    ) -> tuple[str, list[dict[str, Any]]]:
        def button(
            button_id: str, label: str, action: str, style: int
        ) -> dict[str, Any]:
            return self._settings_button(token, button_id, label, action, style)

        rows = [
            {
                "buttons": [
                    button("bind", "绑定此群", "bind", 1),
                    button("sync", "应用配置", "sync", 1),
                ]
            },
            {
                "buttons": [
                    button("conditions", "审核条件", "conditions", 1),
                    button("moderation", "消息审查", "moderation", 1),
                ]
            },
            {
                "buttons": [
                    button("keywords", "关键词回复", "keywords", 1),
                    button("bilibili", "B站推送", "bilibili", 1),
                ]
            },
            {"buttons": [button("off", "关闭自动审核", "off", 0)]},
        ]
        entry = self._group_config(group_openid)
        conditions = self._condition_settings(entry) if entry else {}
        moderation = self._moderation_settings(entry)
        mode = (
            "QQ 白名单"
            if entry and entry.get("enabled")
            else "条件审核"
            if conditions.get("enabled")
            else "已关闭"
            if entry
            else "未绑定"
        )
        keyword_rules = (entry or {}).get("keyword_replies")
        keyword_count = (
            sum(
                isinstance(rule, dict) and bool(rule.get("enabled", True))
                for rule in keyword_rules
            )
            if isinstance(keyword_rules, list)
            else 0
        )
        return (
            (
                f"# {self._markdown_text(group_name)}\n"
                f"入群审核：{mode}；消息审查：{'开' if moderation['enabled'] else '关'}；"
                f"本群关键词回复：{keyword_count} 条\n"
                "设置按钮仅群主或群管理员可用。"
            ),
            rows,
        )

    async def _send_settings_panel(
        self,
        client: Any,
        group_openid: str,
        text: str,
        rows: list[dict[str, Any]],
    ) -> None:
        sent = await self._send_group_markdown(
            client,
            group_openid,
            text,
            keyboard={"content": {"rows": rows}},
            policy_auto_recall=False,
        )
        sent_id = str(
            sent.get("id") if isinstance(sent, dict) else getattr(sent, "id", "") or ""
        )
        policy = self._global_policy_for_group(group_openid)
        if sent_id and bool(
            self._policy_value(policy, "settings_panel_auto_recall")
        ):
            self._schedule_settings_recall(client, group_openid, sent_id)

    async def _send_settings_home(
        self,
        client: Any,
        group_openid: str,
        token: str,
        group_name: str,
    ) -> None:
        text, rows = self._settings_home_payload(group_openid, token, group_name)
        await self._send_settings_panel(client, group_openid, text, rows)

    async def _send_condition_settings(
        self,
        client: Any,
        group_openid: str,
        token: str,
        group_name: str,
    ) -> None:
        def button(
            button_id: str, label: str, action: str, style: int
        ) -> dict[str, Any]:
            return self._settings_button(token, button_id, label, action, style)

        rows = [
            {
                "buttons": [
                    button("conditional", "条件审核", "conditional", 1),
                    button("native", "QQ白名单", "native", 1),
                    button("off", "关闭审核", "off", 0),
                ]
            },
            {
                "buttons": [
                    button("uid-on", "UID检查开", "uid_on", 1),
                    button("uid-off", "UID检查关", "uid_off", 0),
                ]
            },
            {
                "buttons": [
                    button("direct-on", "UID直通开", "direct_on", 1),
                    button("direct-off", "UID直通关", "direct_off", 0),
                ]
            },
            {
                "buttons": [
                    button("all", "全部满足", "all", 1),
                    button("any", "任一满足", "any", 1),
                    button("home", "返回主页", "home", 0),
                ]
            },
            {
                "buttons": [
                    button("pending", "未过待审", "pending", 0),
                    button("decline", "未过拒绝", "decline", 0),
                    button("approve", "未过同意", "approve", 0),
                ]
            },
        ]
        entry = self._group_config(group_openid)
        settings = self._condition_settings(entry) if entry else {}
        mode = (
            "QQ 白名单"
            if entry and entry.get("enabled")
            else "条件审核"
            if settings.get("enabled")
            else "已关闭"
            if entry
            else "未绑定"
        )
        logic = (
            "全部满足"
            if settings.get("condition_logic", "all") == "all"
            else "任一满足"
        )
        fallback = {
            "pending": "保留待审",
            "decline": "拒绝",
            "approve": "同意",
        }.get(settings.get("fallback_action", "pending"), "保留待审")
        await self._send_settings_panel(
            client,
            group_openid,
            (
                f"# {self._markdown_text(group_name)} 审核条件\n"
                f"模式：{mode}；UID 检查：{'开' if settings.get('uid_check_enabled', True) else '关'}；"
                f"UID 直通：{'开' if settings.get('uid_exists_auto_approve') else '关'}\n"
                f"组合：{logic}；未通过：{fallback}\n"
                "通过与拒绝关键词请在插件 WebUI 编辑。"
            ),
            rows,
        )

    async def _send_keyword_settings(
        self,
        client: Any,
        group_openid: str,
        token: str,
        group_name: str,
    ) -> None:
        def active_rules(value: Any) -> list[dict[str, Any]]:
            return (
                [
                    rule
                    for rule in value
                    if isinstance(rule, dict) and bool(rule.get("enabled", True))
                ]
                if isinstance(value, list)
                else []
            )

        def rule_label(rule: dict[str, Any]) -> str:
            name = str(rule.get("name") or rule.get("rule_name") or "").strip()
            if name:
                return name
            keywords = rule.get("keywords", rule.get("keyword", ""))
            if isinstance(keywords, list):
                keywords = "/".join(str(item) for item in keywords[:2])
            return str(keywords or "未命名规则").strip()[:24]

        entry = self._group_config(group_openid)
        policy = self._global_policy_for_group(group_openid)
        group_rules = active_rules((entry or {}).get("keyword_replies"))
        global_rules = active_rules(self.config.get("global_keyword_replies"))
        names = "、".join(rule_label(rule) for rule in group_rules[:3]) or "无"
        cooldown = self._bounded_int(
            self._policy_value(policy, "keyword_reply_cooldown_seconds"), 0, 0, 86_400
        )
        recall = self._bounded_int(
            self._policy_value(policy, "keyword_reply_recall_seconds"),
            0,
            0,
            120,
        )
        rows = [
            {
                "buttons": [
                    self._settings_button(token, "home", "返回主页", "home", 0),
                    self._settings_button(
                        token, "moderation", "消息审查", "moderation", 1
                    ),
                    self._settings_button(token, "bilibili", "B站推送", "bilibili", 1),
                ]
            }
        ]
        await self._send_settings_panel(
            client,
            group_openid,
            (
                f"# {self._markdown_text(group_name)} 关键词回复\n"
                f"本群：{len(group_rules)} 条（{self._markdown_text(names, 96)}）；"
                f"全局：{len(global_rules)} 条\n"
                f"每群冷却：{cooldown} 秒；回复撤回：{recall if recall else '关闭'}"
                f"{' 秒' if recall else ''}\n"
                "规则名称、关键词 AND/OR、回复内容和覆盖群请在插件 WebUI 编辑。"
            ),
            rows,
        )

    async def _send_bilibili_settings(
        self,
        client: Any,
        group_openid: str,
        token: str,
        group_name: str,
    ) -> None:
        entry = self._group_config(group_openid)
        rows = [
            {
                "buttons": [
                    self._settings_button(
                        token, "dynamic-on", "动态推送开", "bili_dynamic_on", 1
                    ),
                    self._settings_button(
                        token, "dynamic-off", "动态推送关", "bili_dynamic_off", 0
                    ),
                ]
            },
            {
                "buttons": [
                    self._settings_button(
                        token, "live-on", "直播推送开", "bili_live_on", 1
                    ),
                    self._settings_button(
                        token, "live-off", "直播推送关", "bili_live_off", 0
                    ),
                ]
            },
            {"buttons": [self._settings_button(token, "home", "返回主页", "home", 0)]},
        ]
        uids = self._bilibili_uids(entry) if entry else []
        await self._send_settings_panel(
            client,
            group_openid,
            (
                f"# {self._markdown_text(group_name)} B站推送\n"
                f"UP 主：{len(uids)} 个；"
                f"动态：{'开' if entry and entry.get('bilibili_dynamic_enabled') else '关'}；"
                f"直播：{'开' if entry and entry.get('bilibili_live_enabled') else '关'}\n"
                "UP 主 UID 请在插件 WebUI 编辑，保存后立即生效。"
            ),
            rows,
        )

    async def _send_moderation_settings(
        self,
        client: Any,
        group_openid: str,
        token: str,
        group_name: str,
    ) -> None:
        def button(
            button_id: str, label: str, action: str, style: int
        ) -> dict[str, Any]:
            return {
                "id": button_id,
                "render_data": {
                    "label": label,
                    "visited_label": label,
                    "style": style,
                },
                "action": {
                    "type": 1,
                    "permission": {"type": 1},
                    "data": f"qqgs:{token}:{action}",
                    "unsupport_tips": "当前 QQ 版本不支持设置按钮",
                },
            }

        entry = self._group_config(group_openid, required=True)
        settings = self._moderation_settings(entry)
        verification_recall, verification_timeout = self._verification_policy(group_openid)
        rows = [
            {
                "buttons": [
                    button("mod-on", "审查开启", "mod_on", 1),
                    button("mod-off", "审查关闭", "mod_off", 0),
                ]
            },
            {
                "buttons": [
                    button("ai-on", "AI开启", "ai_on", 1),
                    button("ai-off", "AI关闭", "ai_off", 0),
                ]
            },
            {
                "buttons": [
                    button("image-on", "连图开启", "image_on", 1),
                    button("image-off", "连图关闭", "image_off", 0),
                ]
            },
            {
                "buttons": [
                    button("repeat-on", "复读开启", "repeat_on", 1),
                    button("repeat-off", "复读关闭", "repeat_off", 0),
                ]
            },
            {
                "buttons": [
                    button("verify-on", "兜底验证开", "verify_on", 1),
                    button("verify-off", "兜底验证关", "verify_off", 0),
                    button("home", "返回主页", "home", 0),
                ]
            },
        ]
        text = (
            f"# {self._markdown_text(group_name)} 消息审查\n"
            f"总开关：{'开' if settings['enabled'] else '关'}；"
            f"AI（全局）：{'开' if settings['ai_enabled'] else '关'}；"
            f"连图：{'开' if settings['image_enabled'] else '关'}；"
            f"复读：{'开' if settings['repeat_enabled'] else '关'}\n"
            f"图片阈值：{settings['image_count']} 条/{settings['image_window']} 秒；"
            f"跨成员至少 {settings['image_group_min_members']} 人\n"
            f"兜底真人验证：{'开' if entry.get('fallback_human_verify_enabled') else '关'}；"
            f"验证消息{'自动撤回' if verification_recall else '保留'}；超时 {verification_timeout} 秒\n"
            "关键词和阈值请在插件页面配置。"
        )
        sent = await self._send_group_markdown(
            client,
            group_openid,
            text,
            keyboard={"content": {"rows": rows}},
            policy_auto_recall=False,
        )
        sent_id = str(
            sent.get("id") if isinstance(sent, dict) else getattr(sent, "id", "") or ""
        )
        policy = self._global_policy_for_group(group_openid)
        if sent_id and bool(
            self._policy_value(policy, "settings_panel_auto_recall")
        ):
            self._schedule_settings_recall(client, group_openid, sent_id)

    def _schedule_settings_recall(
        self,
        client: Any,
        group_openid: str,
        message_id: str,
    ) -> None:
        self._schedule_recall(
            client,
            group_openid,
            message_id,
            SETTINGS_MESSAGE_TTL,
            "settings",
        )

    def _schedule_recall(
        self,
        client: Any,
        group_openid: str,
        message_id: str,
        delay: int,
        kind: str,
    ) -> None:
        task = asyncio.create_task(
            self._recall_message(client, group_openid, message_id, delay, kind),
            name=f"qqgroup-admin-{kind}-recall",
        )
        self._recall_tasks.add(task)
        task.add_done_callback(self._recall_tasks.discard)

    async def _recall_settings_message(
        self,
        client: Any,
        group_openid: str,
        message_id: str,
    ) -> None:
        await self._recall_message(
            client,
            group_openid,
            message_id,
            SETTINGS_MESSAGE_TTL,
            "审核设置",
        )

    async def _recall_message(
        self,
        client: Any,
        group_openid: str,
        message_id: str,
        delay: int,
        kind: str,
    ) -> None:
        await asyncio.sleep(min(delay, QQ_RECALL_SAFE_DELAY_SECONDS))
        await self._recall_messages(QQGroupAPI(client), group_openid, [message_id])

    @guarded
    async def bot_state(self, event: AstrMessageEvent):
        """查询机器人在当前群的状态。"""
        _, group_openid, _ = self._context(event)
        data = await self._api(event).get_bot_state(group_openid)
        roles = {"member": "普通成员", "owner": "群主", "admin": "管理员"}
        settings = {
            "all": "全部消息",
            "only_mention": "仅提及消息",
            "mention_and_context": "提及消息及上下文",
        }
        permissions = {
            item["permission"]: item.get("group_authorized")
            for item in data.get("admin_permissions") or []
            if isinstance(item, dict) and "permission" in item
        }
        labels = {"remove_member": "移除成员", "recall_others_message": "撤回他人消息", "at_all_members": "@全体成员"}
        grants = {True: "已授权", False: "未授权"}
        yield event.plain_result(
            "\n".join(
                [
                    f"机器人 OpenID：{self._value(data.get('member_openid'))}",
                    f"入群时间：{self._value(data.get('joined_at'))}",
                    f"群角色：{roles.get(data.get('member_role'), self._value(data.get('member_role')))}",
                    f"接收消息：{settings.get(data.get('recv_msg_setting'), self._value(data.get('recv_msg_setting')))}",
                    f"允许主动消息：{'是' if data.get('allow_proactive_msg') else '否'}",
                    *(f"{label}：{grants.get(permissions.get(key), '未返回')}"
                      for key, label in labels.items()),
                ]
            )
        )

    @guarded
    async def join_list(
        self,
        event: AstrMessageEvent,
        cursor: str = "",
    ):
        """分页查询入群申请并发送管理员审批按钮。"""
        _, group_openid, _ = self._context(event)
        data = await self._api(event).list_join_requests(
            group_openid,
            limit=JOIN_LIST_LIMIT,
            cursor=cursor,
        )
        requests = data.get("list") or []
        if not requests:
            yield event.plain_result("当前没有待审入群申请。")
            return

        lines = [f"# 入群申请（{len(requests)} 条）"]
        rows = []
        for index, item in enumerate(requests, 1):
            member_openid = str(item.get("member_openid") or "")
            join_request_id = str(item.get("join_request_id") or "")
            lines.extend(
                [
                    f"\n## {index}\\. {self._markdown_text(item.get('username'))}",
                    f"验证：{self._markdown_text(verification_text(item))}",
                    f"风险：{self._markdown_text(item.get('risk_tips'))}",
                    f"时间：{self._markdown_text(item.get('apply_at'))}",
                ]
            )
            if not member_openid or not join_request_id:
                continue
            token = self._approval_token(
                group_openid,
                member_openid,
                join_request_id,
                request=item,
            )
            rows.append(
                {
                    "buttons": [
                        {
                            "id": f"approve-{index}",
                            "render_data": {
                                "label": f"同意 {index}",
                                "visited_label": f"已选择 {index}",
                                "style": 1,
                            },
                            "action": {
                                "type": 1,
                                "permission": {"type": 1},
                                "data": f"qqga:{token}:approve",
                                "unsupport_tips": "当前 QQ 版本不支持审批按钮",
                            },
                        },
                        {
                            "id": f"decline-{index}",
                            "render_data": {
                                "label": f"拒绝 {index}",
                                "visited_label": f"已选择 {index}",
                                "style": 0,
                            },
                            "action": {
                                "type": 1,
                                "permission": {"type": 1},
                                "data": f"qqga:{token}:decline",
                                "unsupport_tips": "当前 QQ 版本不支持审批按钮",
                            },
                        },
                    ]
                }
            )

        next_cursor = str(data.get("next_cursor") or "")
        if next_cursor:
            name = self._markdown_text(self.commands.current.name("joins"))
            lines.append(f"\n下一页：/{name} {self._markdown_text(next_cursor)}")
        message_id = str(getattr(event.message_obj, "message_id", "") or "")
        try:
            client = self._client(event)
            sent = await self._send_group_markdown(
                client,
                group_openid,
                "\n".join(lines),
                keyboard={"content": {"rows": rows}},
                message_id=message_id,
                policy_auto_recall=False,
            )
            self._schedule_policy_recall(client, group_openid, sent, event=event)
        except Exception as exc:
            detail = self._plain_text(exc, 240)
            self.logger.warning("发送审批按钮失败：%s", exc)
            raise RuntimeError(
                "发送审批按钮失败；请确认 Markdown 和自定义按钮权限"
                f"（QQ 返回：{detail}）"
            ) from exc
        if hasattr(event, "stop_event"):
            event.stop_event()

    @guarded
    async def mute_state(self, event: AstrMessageEvent):
        """查询全员规则和当前成员禁言。"""
        _, group_openid, _ = self._context(event)
        data = await self._api(event).get_mute_state(group_openid)
        global_rule = data.get("global_rule") or {}
        lines = [f"全员禁言模式：{self._value(global_rule.get('mode'))}"]
        for rule in global_rule.get("schedule_rules") or []:
            lines.append(
                "定时规则 "
                f"{self._value(rule.get('task_id'))}：{self._value(rule.get('start_at'))}"
                f" -> {self._value(rule.get('end_at'))}，"
                f"{'启用' if rule.get('enabled') else '停用'}"
            )
        for rule in global_rule.get("recurring_rules") or []:
            lines.append(
                "周期规则 "
                f"{self._value(rule.get('task_id'))}：周{self._list(rule.get('weekdays'))} "
                f"{self._value(rule.get('start_time'))}-{self._value(rule.get('end_time'))}，"
                f"{'启用' if rule.get('enabled') else '停用'}"
            )
        members = data.get("members") or []
        lines.append(f"当前成员禁言：{len(members)} 人")
        for member in members:
            lines.append(
                f"- {self._value(member.get('username'))} "
                f"({self._value(member.get('member_openid'))}) "
                f"至 {self._value(member.get('mute_expire_at'))}"
            )
        for result in self._results(event, "\n".join(lines)):
            yield result

    async def _set_mute(
        self,
        event: AstrMessageEvent,
        member_openid: str,
        duration: str,
    ) -> tuple[str, str]:
        _, group_openid, _ = self._context(event)
        member = self._target_member(event, member_openid)
        if not duration:
            raise ValueError("请指定禁言时长")
        expire_at = await self._mute_members(self._api(event), group_openid, [member], duration)
        return member, expire_at

    @staticmethod
    async def _mute_members(
        api: QQGroupAPI, group: str, members: list[str], duration: str
    ) -> str:
        state = await api.get_mute_state(group) if duration else {}
        muted = {item.get("member_openid") for item in state.get("members") or []}
        expire_at = future_rfc3339(parse_duration(duration)) if duration else ""
        await api.set_member_mutes(group, [
            {
                "op": ("update" if member in muted else "add") if duration else "del",
                "member_openid": member,
                "mute_expire_at": expire_at,
            }
            for member in members
        ])
        return expire_at

    async def _send_mute_success(
        self,
        event: AstrMessageEvent,
        member_openid: str,
        duration: str,
        expire_at: str,
    ) -> Any | None:
        _, group_openid, _ = self._context(event)
        policy = self._global_policy_for_group(group_openid)
        template = str(
            self._policy_value(policy, "mute_success_message")
            or "已设置禁言，至 {expire_at}。"
        )
        legacy_at = bool(self.config.get("mute_reply_at_member", False))
        has_at_variable = "{at_user}" in template
        if legacy_at and not has_at_variable:
            template = "{at_user} " + template
            has_at_variable = True
        template = (
            template.replace("{duration}", duration)
            .replace("{expire_at}", expire_at)
            .replace("{member_openid}", member_openid)
        )
        if not has_at_variable and not legacy_at:
            return event.plain_result(template[:1000])

        if not template.strip():
            return None

        message_id = str(getattr(event.message_obj, "message_id", "") or "")
        if hasattr(event, "stop_event"):
            event.stop_event()
        try:
            client = self._client(event)
            sent = await self._send_group_notice(
                client,
                group_openid,
                template,
                member_openid=member_openid,
                message_id=message_id,
                policy_auto_recall=False,
            )
            self._schedule_policy_recall(client, group_openid, sent, event=event)
        except Exception as exc:  # noqa: BLE001 - mute already succeeded
            self.logger.warning("发送禁言成功回复失败：%s", exc)
        return None

    @guarded
    async def mute_member(
        self,
        event: AstrMessageEvent,
        member_openid: str,
        duration: str,
    ):
        """新增或更新成员禁言，最长 30 天。"""
        member, expire_at = await self._set_mute(event, member_openid, duration)
        result = await self._send_mute_success(
            event,
            member,
            duration,
            expire_at,
        )
        if result is not None:
            yield result

    @guarded
    async def mute_remove(self, event: AstrMessageEvent, member_openid: str = ""):
        """立即解除成员禁言。"""
        _, group_openid, _ = self._context(event)
        member = self._target_member(event, member_openid or "@")
        await self._api(event).set_member_mutes(
            group_openid,
            [{"op": "del", "member_openid": member, "mute_expire_at": ""}],
        )
        yield event.plain_result("已解除禁言。")

    async def _recall_recent(
        self,
        event: AstrMessageEvent,
        target_or_count: str,
        count: str = "",
    ) -> str:
        _, group_openid, _ = self._context(event)
        value = str(target_or_count or "1").strip()
        member_openid = ""
        if count:
            member_openid = self._target_member(event, value)
            requested = self._recall_count(count)
        elif value.isdigit():
            requested = self._recall_count(value)
        else:
            member_openid = self._target_member(event, value)
            requested = 1
        current_message_id = str(
            getattr(event.message_obj, "message_id", "") or ""
        )
        message_ids = self._moderation.newest_message_ids(
            group_openid,
            requested,
            member_openid=member_openid,
            exclude_message_id=current_message_id,
        )
        if not message_ids:
            return (
                "缓存内没有可撤回的消息。QQ 官方只允许撤回最近 2 分钟内机器人"
                "实际收到的普通成员消息；请确认已开启“接收所有群消息”。"
            )
        failed = await self._recall_messages(
            self._api(event),
            group_openid,
            message_ids,
        )
        succeeded = len(message_ids) - len(failed)
        missing = requested - len(message_ids)
        scope = "该成员" if member_openid else "本群"
        parts = [f"已撤回{scope}最近 {succeeded} 条消息"]
        if failed:
            parts.append(f"{len(failed)} 条撤回失败")
        if missing:
            parts.append(f"缓存不足 {missing} 条")
        return "；".join(parts) + "。"

    @guarded
    async def recall_recent_messages(
        self,
        event: AstrMessageEvent,
        target_or_count: str = "1",
        count: str = "",
    ):
        """撤回本群或指定普通成员最近收到的消息。"""
        yield event.plain_result(
            await self._recall_recent(event, target_or_count, count)
        )

    async def _whole_mute_capability(self, event: AstrMessageEvent) -> str:
        _, group_openid, _ = self._context(event)
        state = await self._api(event).get_mute_state(group_openid)
        mode = str((state.get("global_rule") or {}).get("mode") or "-")
        return (
            "未执行：QQ 官方群 OpenAPI 当前只开放全员禁言规则查询，"
            f"没有写入全体禁言或解禁的接口。当前全员模式：{mode}。"
        )

    @guarded
    async def mute_all(self, event: AstrMessageEvent):
        """报告 QQ 官方群接口的全员禁言写入能力。"""
        yield event.plain_result(await self._whole_mute_capability(event))

    @guarded
    async def unmute_all(self, event: AstrMessageEvent):
        """报告 QQ 官方群接口的全员解禁写入能力。"""
        yield event.plain_result(await self._whole_mute_capability(event))

    @staticmethod
    async def _find_strategy(api: QQGroupAPI, group_openid: str) -> dict | None:
        strategies = []
        cursor = ""
        seen = set()
        while cursor not in seen and len(seen) < 100:
            seen.add(cursor)
            page = await api.list_strategies(limit=50, cursor=cursor)
            if not isinstance(page, dict) or not isinstance(page.get("strategies"), list):
                raise RuntimeError("QQ 未返回有效的自动审核策略列表")
            strategies.extend(page["strategies"])
            cursor = page.get("next_cursor")
            if not cursor:
                return select_group_strategy(strategies, group_openid)
        raise RuntimeError("自动审核策略分页异常，已停止同步")

    async def _auto_strategy(
        self,
        event: AstrMessageEvent,
        *,
        required: bool,
    ) -> tuple[QQGroupAPI, str, dict[str, Any] | None]:
        _, group_openid, _ = self._context(event)
        api = self._api(event)
        strategy = await self._find_strategy(api, group_openid)
        if required and strategy is None:
            raise ValueError("当前群尚未开启自动审核，请先使用 /自动审核开启")
        return api, group_openid, strategy

    async def _scan_pending(self, api: QQGroupAPI, strategy_id: str) -> str:
        try:
            await api.execute_strategy(strategy_id)
        except QQAPIError as exc:
            return f"\n白名单已保存，但待审申请扫描未启动：{exc}"
        return "\n已启动待审申请扫描，QQ 官方预计约 10 分钟完成。"

    async def _sync_group_config(
        self,
        client: Any,
        group_openid: str,
        entry: dict[str, Any],
        platform_id: str,
        *,
        native_enabled: bool | None = None,
        uid_enabled: bool | None = None,
    ) -> str:
        native_enabled = (
            bool(entry.get("enabled", False))
            if native_enabled is None
            else native_enabled
        )
        uid_enabled = (
            self._condition_settings(entry)["enabled"]
            if uid_enabled is None
            else uid_enabled
        )
        if uid_enabled and native_enabled:
            raise ValueError(
                "QQ 号码白名单会绕过 UID 和关键词检查，两种自动审核不能同时启用"
            )

        api = QQGroupAPI(client)
        if native_enabled or uid_enabled:
            state = await api.get_bot_state(group_openid)
            role = str(state.get("member_role") or "unknown")
            if role not in GROUP_ADMIN_ROLES:
                raise RuntimeError(
                    f"QQ 返回机器人在当前群的角色为 {role}，"
                    "启用自动审核需要 admin 或 owner"
                )
        strategy = await self._find_strategy(api, group_openid)
        strategy_id = self._strategy_id(strategy) if strategy else ""
        managed_id = str(entry.get("managed_strategy_id") or "")
        if strategy is not None and managed_id != strategy_id:
            raise ValueError(
                "当前群已有未由本插件管理的 QQ 官方策略，不能自动接管或删除"
            )

        entry["enabled"] = native_enabled
        entry["uid_review_enabled"] = uid_enabled
        entry["platform_id"] = platform_id
        if not native_enabled:
            if strategy is not None:
                await api.delete_strategy(strategy_id)
            entry["managed_strategy_id"] = ""
            entry["applied_whitelist"] = ""
            self._save_config()
            return (
                "条件审核已启用。"
                if uid_enabled
                else "两种自动审核均已关闭，群绑定已保留。"
            )

        desired = parse_qq_number_text(str(entry.get("whitelist_qq_numbers") or ""))
        if strategy is None:
            strategy = await api.create_strategy(
                group_openids=[group_openid],
                is_enable="on",
                remark="AstrBot WebUI 自动审核",
            )
            strategy_id = self._strategy_id(strategy)
            self._save_group_config(entry, strategy_id, [])
        else:
            await api.update_strategy(strategy_id, {"is_enable": "on"})

        applied = parse_qq_number_text(str(entry.get("applied_whitelist") or ""))
        additions, removals = whitelist_diff(desired, applied)
        current = list(applied)
        for start in range(0, len(removals), 10_000):
            batch = removals[start : start + 10_000]
            await api.update_whitelist(strategy_id, op="del", users=batch)
            removed = set(batch)
            current = [user for user in current if user not in removed]
            self._save_group_config(entry, strategy_id, current)
        for start in range(0, len(additions), 10_000):
            batch = additions[start : start + 10_000]
            await api.update_whitelist(strategy_id, op="add", users=batch)
            current.extend(batch)
            self._save_group_config(entry, strategy_id, current)
        scan_result = (
            await self._scan_pending(api, strategy_id)
            if bool(entry.get("scan_pending", True)) and desired
            else ""
        )
        self._save_group_config(entry, strategy_id, desired)
        return (
            f"QQ 号码白名单已同步：{len(desired)} 人，"
            f"新增 {len(additions)} 人，移除 {len(removals)} 人。{scan_result}"
        )

    async def _apply_settings_button(
        self,
        client: Any,
        group_openid: str,
        platform_id: str,
        action: str,
        group_name: str,
    ) -> None:
        entry = await self._bind_group(
            client,
            group_openid,
            platform_id,
            group_name,
        )
        if action == "bind":
            return
        updates = {
            "uid_on": ("uid_check_enabled", True),
            "uid_off": ("uid_check_enabled", False),
            "direct_on": ("uid_exists_auto_approve", True),
            "direct_off": ("uid_exists_auto_approve", False),
            "all": ("condition_logic", "all"),
            "any": ("condition_logic", "any"),
            "pending": ("fallback_action", "pending"),
            "decline": ("fallback_action", "decline"),
            "approve": ("fallback_action", "approve"),
            "mod_on": ("moderation_enabled", True),
            "mod_off": ("moderation_enabled", False),
            "verify_on": ("fallback_human_verify_enabled", True),
            "verify_off": ("fallback_human_verify_enabled", False),
            "bili_dynamic_on": ("bilibili_dynamic_enabled", True),
            "bili_dynamic_off": ("bilibili_dynamic_enabled", False),
            "bili_live_on": ("bilibili_live_enabled", True),
            "bili_live_off": ("bilibili_live_enabled", False),
        }
        if action in updates:
            if action in {
                "bili_dynamic_on",
                "bili_live_on",
            } and not self._bilibili_uids(entry):
                raise ValueError("请先在插件 WebUI 配置 B站 UP 主 UID")
            key, value = updates[action]
            entry[key] = value
            if action == "uid_off":
                entry["uid_exists_auto_approve"] = False
            elif action == "direct_on":
                entry["uid_check_enabled"] = True
            self._save_config()
            return
        if action in {"image_on", "image_off", "repeat_on", "repeat_off"}:
            policy_keys = {
                "image_on": ("global_image_spam_enabled", True),
                "image_off": ("global_image_spam_enabled", False),
                "repeat_on": ("global_repeat_review_enabled", True),
                "repeat_off": ("global_repeat_review_enabled", False),
            }
            key, value = policy_keys[action]
            self._set_global_policy_value_for_group(group_openid, key, value)
            self._save_config()
            return
        if action in {"ai_on", "ai_off"}:
            # AI review is intentionally global; the group button only
            # changes the single top-level switch.
            self.config[GLOBAL_AI_ENABLED_KEY] = action == "ai_on"
            self._save_config()
            return
        if action in {"uid", "conditional"}:
            await self._sync_group_config(
                client,
                group_openid,
                entry,
                platform_id,
                native_enabled=False,
                uid_enabled=True,
            )
        elif action == "native":
            await self._sync_group_config(
                client,
                group_openid,
                entry,
                platform_id,
                native_enabled=True,
                uid_enabled=False,
            )
        elif action == "off":
            await self._sync_group_config(
                client,
                group_openid,
                entry,
                platform_id,
                native_enabled=False,
                uid_enabled=False,
            )
        else:
            await self._sync_group_config(
                client,
                group_openid,
                entry,
                platform_id,
            )

    def _web_group(self, entry: dict[str, Any]) -> dict[str, Any]:
        group_openid = str(entry.get("group_openid") or "").strip()
        group_name = str(entry.get("group_name") or "").strip()
        native_enabled = bool(entry.get("enabled", False))
        settings = self._condition_settings(entry)
        moderation = self._moderation_settings(entry)
        condition_enabled = settings["enabled"]
        mode = (
            "native"
            if native_enabled
            else "conditional"
            if condition_enabled
            else "off"
        )
        bound = bool(entry.get("platform_id"))
        managed = bool(entry.get("managed_strategy_id"))
        desired = parse_qq_number_text(str(entry.get("whitelist_qq_numbers") or ""))
        applied = parse_qq_number_text(str(entry.get("applied_whitelist") or ""))
        synchronized = (
            bound and managed and desired == applied
            if mode == "native"
            else bound and not managed
            if mode == "conditional"
            else not managed
        )
        keyword_replies = entry.get("keyword_replies")
        if not isinstance(keyword_replies, list):
            keyword_replies = []
        return {
            "group_name": group_name or f"未绑定群 {group_openid[:8]}",
            "group_openid": group_openid,
            "mode": mode,
            "bound": bound,
            "synchronized": synchronized,
            "whitelist_qq_numbers": "\n".join(desired),
            "uid_check_enabled": settings["uid_check_enabled"],
            "uid_exists_auto_approve": settings["uid_exists_auto_approve"],
            "approve_keywords": "\n".join(settings["approve_keywords"]),
            "reject_keywords": "\n".join(settings["reject_keywords"]),
            "condition_logic": settings["condition_logic"],
            "fallback_action": settings["fallback_action"],
            "fallback_human_verify_enabled": settings["fallback_human_verify_enabled"],
            "moderation_enabled": moderation["enabled"],
            "moderation_exempt_admins": moderation["exempt_admins"],
            "member_blacklist": "\n".join(moderation["member_blacklist"]),
            "member_whitelist": "\n".join(moderation["member_whitelist"]),
            "blacklist_reply": moderation["blacklist_reply"],
            "blacklist_at_member": moderation["blacklist_at"],
            "message_reject_keywords": "\n".join(moderation["keywords"]),
            "message_reject_reply": moderation["keyword_reply"],
            "message_reject_at_member": moderation["keyword_at"],
            "ai_review_enabled": moderation["ai_enabled"],
            "ai_review_provider_id": moderation["ai_provider_id"],
            "ai_review_fallback_provider_ids": list(
                moderation["ai_fallback_provider_ids"]
            ),
            # Legacy clients expect one fallback field; expose the first only.
            "ai_review_fallback_provider_id": (
                moderation["ai_fallback_provider_ids"][0]
                if moderation["ai_fallback_provider_ids"]
                else ""
            ),
            "image_keyword_review_enabled": moderation["image_keyword_enabled"],
            "image_reject_keywords": "\n".join(moderation["image_keywords"]),
            "image_reject_reply": moderation["image_keyword_reply"],
            "image_reject_at_member": moderation["image_keyword_at"],
            "image_spam_enabled": moderation["image_enabled"],
            "image_spam_count": moderation["image_count"],
            "image_spam_window_seconds": moderation["image_window"],
            "image_spam_group_min_members": moderation[
                "image_group_min_members"
            ],
            "image_spam_recall_count": moderation["image_recall_count"],
            "image_spam_reply": moderation["image_spam_reply"],
            "image_spam_at_member": moderation["image_spam_at"],
            "repeat_review_enabled": moderation["repeat_enabled"],
            "repeat_count": moderation["repeat_count"],
            "repeat_window_seconds": moderation["repeat_window"],
            "repeat_mute_min_seconds": moderation["repeat_mute_min"],
            "repeat_mute_max_seconds": moderation["repeat_mute_max"],
            "repeat_reply": moderation["repeat_reply"],
            "repeat_at_member": moderation["repeat_at"],
            "bilibili_uids": "\n".join(self._bilibili_uids(entry)),
            "bilibili_dynamic_enabled": bool(
                entry.get("bilibili_dynamic_enabled", False)
            ),
            "bilibili_live_enabled": bool(entry.get("bilibili_live_enabled", False)),
            "keyword_replies": keyword_replies,
            "scan_pending": bool(entry.get("scan_pending", True)),
            "button_reject_reason": str(
                entry.get("button_reject_reason") or "管理员拒绝"
            ),
        }

    async def web_groups(self) -> list[dict[str, Any]]:
        entries = self.config.get("auto_review_groups") or []
        if not isinstance(entries, list):
            raise TypeError("WebUI 自动审核配置格式错误")
        return [
            self._web_group(entry)
            for entry in entries
            if isinstance(entry, dict) and str(entry.get("group_openid") or "").strip()
        ]

    async def web_welcome_rules(self) -> dict[str, Any]:
        """Return welcome rules together with the currently bound groups."""
        groups = [group for group in await self.web_groups() if group.get("bound")]
        return {
            "rules": normalize_welcome_rules(self.config.get(WELCOME_RULES_KEY, [])),
            "groups": groups,
        }

    async def web_save_welcome_rules(self, settings: dict[str, Any]) -> dict[str, Any]:
        rules = normalize_welcome_rules(settings.get("rules", []))
        allowed = {
            str(group.get("group_openid") or "").strip()
            for group in await self.web_groups()
            if str(group.get("group_openid") or "").strip()
        }
        existing = self.config.get(WELCOME_RULES_KEY, [])
        if isinstance(existing, list):
            for rule in existing:
                if isinstance(rule, dict):
                    allowed.update(self._welcome_rule_groups(rule))
        for rule in rules:
            selected = [item for item in self._welcome_rule_groups(rule) if item in allowed]
            rule["group_openids"] = list(dict.fromkeys(selected))
        self.config[WELCOME_RULES_KEY] = rules
        self._save_config()
        return await self.web_welcome_rules()

    async def web_global_keyword_replies(self) -> dict[str, Any]:
        raw_rules = self.config.get("global_keyword_replies") or []
        if not isinstance(raw_rules, list):
            raise TypeError("WebUI 全局关键词回复配置格式错误")
        rules = []
        for raw in raw_rules:
            if not isinstance(raw, dict):
                continue
            keywords = raw.get("keywords", raw.get("keyword", ""))
            if isinstance(keywords, list):
                keywords = "\n".join(str(item) for item in keywords)
            groups = raw.get("group_openids", [])
            if isinstance(groups, str):
                groups = [
                    value
                    for value in re.split(r"[\s,，;；]+", groups.strip())
                    if value and value != "*"
                ]
            rules.append(
                {
                    "name": str(raw.get("name") or raw.get("keyword") or "未命名规则"),
                    "keywords": str(keywords or ""),
                    "condition_logic": str(
                        raw.get("condition_logic") or raw.get("keyword_logic") or "any"
                    ),
                    "reply": str(raw.get("reply") or ""),
                    "match_type": str(raw.get("match_type") or "contains"),
                    "group_openids": groups if isinstance(groups, list) else [],
                    "enabled": bool(raw.get("enabled", True)),
                }
            )
        return {
            "rules": rules,
            "keyword_reply_cooldown_seconds": self._bounded_int(
                self.config.get("keyword_reply_cooldown_seconds"), 0, 0, 3_600
            ),
            "keyword_reply_recall_seconds": self._bounded_int(
                self.config.get("keyword_reply_recall_seconds"), 0, 0, 120
            ),
        }

    async def web_save_global_keyword_replies(
        self,
        settings: dict[str, Any],
    ) -> dict[str, Any]:
        self.config["global_keyword_replies"] = list(settings["rules"])
        if "keyword_reply_cooldown_seconds" in settings:
            self.config["keyword_reply_cooldown_seconds"] = int(
                settings["keyword_reply_cooldown_seconds"]
            )
        if "keyword_reply_recall_seconds" in settings:
            self.config["keyword_reply_recall_seconds"] = int(
                settings["keyword_reply_recall_seconds"]
            )
        self._save_config()
        return await self.web_global_keyword_replies()

    def _global_policy_profiles_for_web(self) -> list[dict[str, Any]]:
        configured = self._configured_global_policies()
        if not configured:
            configured = [self._legacy_global_policy()]
        group_entries = [
            entry
            for entry in (self.config.get("auto_review_groups") or [])
            if isinstance(entry, dict) and str(entry.get("group_openid") or "").strip()
        ]
        legacy_media_fields = {
            "global_image_spam_enabled": "image_spam_enabled",
            "global_image_spam_count": "image_spam_count",
            "global_image_spam_window_seconds": "image_spam_window_seconds",
            "global_image_spam_group_min_members": "image_spam_group_min_members",
            "global_image_spam_recall_count": "image_spam_recall_count",
            "global_image_spam_reply": "image_spam_reply",
            "global_image_spam_at_member": "image_spam_at_member",
            "global_repeat_review_enabled": "repeat_review_enabled",
            "global_repeat_count": "repeat_count",
            "global_repeat_window_seconds": "repeat_window_seconds",
            "global_repeat_mute_min_seconds": "repeat_mute_min_seconds",
            "global_repeat_mute_max_seconds": "repeat_mute_max_seconds",
            "global_repeat_reply": "repeat_reply",
            "global_repeat_at_member": "repeat_at_member",
        }
        legacy_global = self._legacy_global_policy()
        profiles = []
        for index, raw in enumerate(configured, 1):
            profile = {
                "name": "默认全局策略",
                "enabled": True,
                "group_openids": [],
                **{
                    key: (list(value) if isinstance(value, list) else value)
                    for key, value in GLOBAL_POLICY_DEFAULTS.items()
                },
            }
            profile.update(
                {
                    key: (list(value) if isinstance(value, list) else value)
                    for key, value in raw.items()
                    if key in GLOBAL_POLICY_DEFAULTS
                }
            )
            for key in GLOBAL_INHERIT_POLICY_KEYS:
                if key not in raw and key in legacy_global:
                    value = legacy_global[key]
                    profile[key] = list(value) if isinstance(value, list) else value
            profile["profile_id"] = str(
                raw.get("profile_id") or ("default" if index == 1 else f"profile-{index}")
            ).strip()[:64]
            profile["name"] = str(raw.get("name") or f"全局策略 {index}").strip()[:80]
            profile["enabled"] = bool(raw.get("enabled", True))
            profile["group_openids"] = self._policy_group_openids(raw)
            legacy_media_values: dict[str, Any] = {}
            # v2.16 profiles can lack the media fields while the old group
            # entries still contain them. Surface uniform legacy values so
            # the new scoped editor reflects the effective runtime behavior.
            scoped_groups = set(profile["group_openids"])
            relevant_entries = (
                [
                    entry
                    for entry in group_entries
                    if not scoped_groups
                    or str(entry.get("group_openid") or "") in scoped_groups
                ]
            )
            for global_key, legacy_key in legacy_media_fields.items():
                if global_key in raw or not relevant_entries:
                    continue
                values = [
                    entry[legacy_key]
                    for entry in relevant_entries
                    if legacy_key in entry
                ]
                if values and all(value == values[0] for value in values[1:]):
                    profile[global_key] = values[0]
                    legacy_media_values[global_key] = values[0]
                elif values:
                    # Mixed legacy values are shown as the safe default. Keep
                    # the displayed value as a round-trip marker so an
                    # unchanged WebUI save does not silently flatten them.
                    legacy_media_values[global_key] = profile[global_key]
            if legacy_media_values:
                profile["_legacy_media_values"] = legacy_media_values
            # AI/OCR controls are global.  Always render the top-level values
            # so stale per-profile copies cannot mislead the WebUI.
            for key in GLOBAL_AI_POLICY_KEYS:
                if key in legacy_global:
                    value = legacy_global[key]
                    profile[key] = list(value) if isinstance(value, list) else value
            profiles.append(profile)
        return profiles

    async def web_global_policies(self) -> dict[str, Any]:
        groups = await self.web_groups()
        bound_groups = [group for group in groups if group.get("bound")]
        return {
            "groups": [
                {
                    "group_name": group["group_name"],
                    "group_openid": group["group_openid"],
                }
                for group in bound_groups
            ],
            "profiles": self._global_policy_profiles_for_web(),
            "global_ai": self._global_ai_values_for_web(),
            "warnings": self._global_policy_scope_warnings(
                {str(group["group_openid"]) for group in bound_groups}
            ),
        }

    async def web_save_global_policies(
        self, settings: dict[str, Any]
    ) -> dict[str, Any]:
        if not isinstance(settings, dict):
            raise TypeError("全局群策略必须是 JSON 对象")
        raw_profiles_value = settings.get("profiles")
        if not isinstance(raw_profiles_value, list):
            raise TypeError("全局群策略必须是列表")
        # A direct caller must obey the same non-empty invariant as the WebUI
        # route; otherwise a malformed save could erase every policy.
        if not raw_profiles_value:
            raise ValueError("至少保留一套全局群策略")
        if any(not isinstance(item, dict) for item in raw_profiles_value):
            raise TypeError("全局群策略条目格式错误")
        raw_profiles = list(raw_profiles_value)
        explicit_global_ai = settings.get("global_ai")
        if explicit_global_ai is not None and not isinstance(explicit_global_ai, dict):
            raise TypeError("全局 AI 配置必须是对象")
        configured_global_ai = self._global_ai_values_for_web()
        if isinstance(explicit_global_ai, dict):
            configured_global_ai.update(
                {
                    key: value
                    for key, value in explicit_global_ai.items()
                    if key in GLOBAL_AI_POLICY_KEYS
                }
            )
        global_ai_values: dict[str, Any] = {}
        for key in GLOBAL_AI_POLICY_KEYS:
            # AI/OCR is a single top-level policy.  Never read legacy copies
            # from a scoped profile: a stale page can submit those fields and
            # otherwise silently roll back the current global model settings.
            value = configured_global_ai.get(key, GLOBAL_POLICY_DEFAULTS[key])
            if key in {GLOBAL_AI_FALLBACKS_KEY, GLOBAL_AI_CONFIRM_FALLBACKS_KEY}:
                value = normalize_provider_ids(value)
            global_ai_values[key] = list(value) if isinstance(value, list) else value
        initial_ai_providers = {
            str(global_ai_values.get(GLOBAL_AI_PROVIDER_KEY) or "").strip(),
            *normalize_provider_ids(global_ai_values.get(GLOBAL_AI_FALLBACKS_KEY)),
        }
        confirm_provider = str(
            global_ai_values.get(GLOBAL_AI_CONFIRM_PROVIDER_KEY) or ""
        ).strip()
        if confirm_provider and confirm_provider in initial_ai_providers:
            raise ValueError("AI 二次确认模型不能与主模型或回退模型重复")
        if any(
            provider in initial_ai_providers or provider == confirm_provider
            for provider in normalize_provider_ids(
                global_ai_values.get(GLOBAL_AI_CONFIRM_FALLBACKS_KEY)
            )
        ):
            raise ValueError("AI 二次确认模型不能与审核模型或确认回退模型重复")
        existing = {
            str(item.get("profile_id") or ""): item
            for item in self._configured_global_policies()
            if str(item.get("profile_id") or "")
        }
        profiles = []
        for index, raw in enumerate(raw_profiles, 1):
            profile_id = str(raw.get("profile_id") or f"profile-{index}").strip()
            existing_raw = existing.get(profile_id, {})
            legacy_values = raw.get("_legacy_media_values")
            if not isinstance(legacy_values, dict):
                legacy_values = {}
            profile = {
                "__template_key": "global_policy",
                "profile_id": profile_id,
                "name": str(raw.get("name") or f"全局策略 {index}").strip(),
                "enabled": bool(raw.get("enabled", True)),
                "group_openids": list(raw.get("group_openids") or []),
            }
            for key in GLOBAL_SCOPED_POLICY_KEYS:
                if (
                    key in GLOBAL_MEDIA_POLICY_KEYS
                    and key in legacy_values
                    and key not in existing_raw
                    and raw.get(key) == legacy_values[key]
                ):
                    continue
                value = raw.get(
                    key,
                    existing_raw.get(key, GLOBAL_POLICY_DEFAULTS[key]),
                )
                profile[key] = list(value) if isinstance(value, list) else value
            profiles.append(profile)
        self.config[GLOBAL_POLICIES_KEY] = profiles
        # Keep an enabled, unscoped profile mirrored for older cached pages.
        # Never copy a group-only profile into the legacy global fallback.
        legacy_profile = next(
            (
                profile
                for profile in profiles
                if bool(profile.get("enabled", True))
                and not self._policy_group_openids(profile)
            ),
            None,
        )
        if legacy_profile is not None:
            for key in GLOBAL_SCOPED_POLICY_KEYS:
                self.config[key] = legacy_profile.get(
                    key, GLOBAL_POLICY_DEFAULTS[key]
                )
        for key, value in global_ai_values.items():
            self.config[key] = list(value) if isinstance(value, list) else value
        self._save_config()
        return await self.web_global_policies()

    async def web_runtime_settings(self) -> dict[str, Any]:
        cookie = str(self.config.get("bilibili_cookie") or "")
        providers = []
        try:
            configured = self.context.get_all_providers()
        except Exception as exc:  # noqa: BLE001 - WebUI remains usable without AI
            self.logger.debug("读取 AI 提供商列表失败：%s", exc)
            configured = []
        for provider in configured:
            try:
                meta = provider.meta()
                provider_id = str(getattr(meta, "id", "") or "").strip()
                if not provider_id:
                    continue
                model = str(getattr(meta, "model", "") or "").strip()
                provider_type = str(getattr(meta, "type", "") or "").strip()
                providers.append(
                    {
                        "id": provider_id,
                        "model": model,
                        "type": provider_type,
                        "label": f"{model} ({provider_id})" if model else provider_id,
                    }
                )
            except Exception as exc:  # noqa: BLE001 - skip malformed providers
                self.logger.debug("忽略无法读取的 AI 提供商：%s", exc)
        bound_groups = [group for group in await self.web_groups() if group.get("bound")]
        return {
            "uid_review_interval_seconds": self._bounded_int(
                self.config.get("uid_review_interval_seconds"), 60, 15, 600
            ),
            "mute_success_message": str(self.config.get("mute_success_message") or ""),
            "settings_panel_auto_recall": bool(
                self.config.get("settings_panel_auto_recall", True)
            ),
            "settings_command_enabled": bool(
                self.config.get("settings_command_enabled", True)
            ),
            "global_reject_keywords": str(
                self.config.get("global_reject_keywords") or ""
            ),
            "global_message_reject_keywords": str(
                self.config.get("global_message_reject_keywords") or ""
            ),
            "global_message_reject_reply": str(
                self.config.get("global_message_reject_reply") or ""
            ),
            "global_message_reject_at_member": bool(
                self.config.get("global_message_reject_at_member", True)
            ),
            "global_member_blacklist": str(
                self.config.get("global_member_blacklist") or ""
            ),
            "global_member_whitelist": str(
                self.config.get("global_member_whitelist") or ""
            ),
            "global_blacklist_reply": str(
                self.config.get("global_blacklist_reply") or ""
            ),
            "global_blacklist_at_member": bool(
                self.config.get("global_blacklist_at_member", True)
            ),
            "global_ai_review_enabled": bool(
                self.config.get(GLOBAL_AI_ENABLED_KEY, False)
            ),
            "global_ai_review_provider_id": str(
                self.config.get(GLOBAL_AI_PROVIDER_KEY) or ""
            ).strip(),
            "global_ai_review_fallback_provider_ids": normalize_provider_ids(
                self.config.get(GLOBAL_AI_FALLBACKS_KEY)
            ),
            "global_ai_review_confirm_provider_id": str(
                self.config.get(GLOBAL_AI_CONFIRM_PROVIDER_KEY) or ""
            ).strip(),
            "global_ai_review_confirm_fallback_provider_ids": normalize_provider_ids(
                self.config.get(GLOBAL_AI_CONFIRM_FALLBACKS_KEY)
            ),
            "global_ai_review_timeout_seconds": self._bounded_int(
                self.config.get(GLOBAL_AI_TIMEOUT_KEY),
                AI_REVIEW_TOTAL_TIMEOUT_SECONDS,
                5,
                120,
            ),
            "global_ai_review_images_enabled": bool(
                self.config.get(GLOBAL_AI_IMAGES_KEY, False)
            ),
            "global_ai_review_block_threshold": self._bounded_int(
                self.config.get(GLOBAL_AI_BLOCK_THRESHOLD_KEY),
                AI_REVIEW_DEFAULT_BLOCK_THRESHOLD,
                50,
                100,
            ),
            "global_ai_review_action": (
                str(self.config.get(GLOBAL_AI_ACTION_KEY) or "record_only")
                if str(self.config.get(GLOBAL_AI_ACTION_KEY) or "record_only")
                in AI_REVIEW_ACTIONS
                else "record_only"
            ),
            "global_ai_reject_reply": str(
                self.config.get("global_ai_reject_reply") or ""
            ),
            "global_ai_reject_at_member": bool(
                self.config.get("global_ai_reject_at_member", True)
            ),
            "global_image_reject_keywords": str(
                self.config.get(GLOBAL_IMAGE_KEYWORDS_KEY) or ""
            ),
            "global_image_reject_reply": str(
                self.config.get("global_image_reject_reply") or ""
            ),
            "global_image_reject_at_member": bool(
                self.config.get("global_image_reject_at_member", True)
            ),
            "global_image_ocr_enabled": bool(
                self.config.get(GLOBAL_IMAGE_OCR_ENABLED_KEY, False)
            ),
            "global_image_ocr_provider_id": str(
                self.config.get(GLOBAL_IMAGE_OCR_PROVIDER_KEY) or ""
            ).strip(),
            "global_image_ocr_timeout_seconds": self._bounded_int(
                self.config.get(GLOBAL_IMAGE_OCR_TIMEOUT_KEY),
                IMAGE_OCR_DEFAULT_TIMEOUT_SECONDS,
                2,
                30,
            ),
            "global_image_ocr_max_images": self._bounded_int(
                self.config.get(GLOBAL_IMAGE_OCR_MAX_IMAGES_KEY),
                IMAGE_OCR_DEFAULT_MAX_IMAGES,
                1,
                3,
            ),
            # Compatibility aliases for older custom pages; behavior remains global.
            "ai_review_enabled": bool(self.config.get(GLOBAL_AI_ENABLED_KEY, False)),
            "ai_review_provider_id": str(
                self.config.get(GLOBAL_AI_PROVIDER_KEY) or ""
            ).strip(),
            "ai_review_fallback_provider_ids": normalize_provider_ids(
                self.config.get(GLOBAL_AI_FALLBACKS_KEY)
            ),
            "ai_review_fallback_provider_id": (
                normalize_provider_ids(self.config.get(GLOBAL_AI_FALLBACKS_KEY))[0]
                if normalize_provider_ids(self.config.get(GLOBAL_AI_FALLBACKS_KEY))
                else ""
            ),
            "bilibili_live_interval_seconds": self._bounded_int(
                self.config.get("bilibili_live_interval_seconds"), 60, 30, 600
            ),
            "bilibili_dynamic_interval_seconds": self._bounded_int(
                self.config.get("bilibili_dynamic_interval_seconds"), 180, 60, 3_600
            ),
            "bilibili_logged_in": "SESSDATA=" in cookie and "bili_jct=" in cookie,
            "providers": providers,
            "global_policies": self._global_policy_profiles_for_web(),
            "global_policy_warnings": self._global_policy_scope_warnings(
                {str(group["group_openid"]) for group in bound_groups}
            ),
            "global_policy_groups": [
                {
                    "group_name": group["group_name"],
                    "group_openid": group["group_openid"],
                }
                for group in bound_groups
            ],
            "global_ai": self._global_ai_values_for_web(),
        }

    async def web_save_runtime_settings(
        self,
        settings: dict[str, Any],
    ) -> dict[str, Any]:
        ai_keys = {
            "global_ai_review_enabled",
            "global_ai_review_provider_id",
            "global_ai_review_fallback_provider_ids",
            "global_ai_review_confirm_provider_id",
            "global_ai_review_confirm_fallback_provider_ids",
            "ai_review_enabled",
            "ai_review_provider_id",
            "ai_review_fallback_provider_ids",
            "ai_review_fallback_provider_id",
        }
        if ai_keys.intersection(settings):
            settings = dict(settings)
            primary = str(
                settings.get(
                    "global_ai_review_provider_id",
                    settings.get(
                        "ai_review_provider_id",
                        self.config.get(GLOBAL_AI_PROVIDER_KEY),
                    ),
                )
                or ""
            ).strip()
            fallback_ids = normalize_provider_ids(
                settings.get(
                    "global_ai_review_fallback_provider_ids",
                    settings.get(
                        "ai_review_fallback_provider_ids",
                        settings.get(
                            "ai_review_fallback_provider_id",
                            self.config.get(GLOBAL_AI_FALLBACKS_KEY),
                        ),
                    ),
                )
            )
            confirm_provider = str(
                settings.get(
                    "global_ai_review_confirm_provider_id",
                    self.config.get(GLOBAL_AI_CONFIRM_PROVIDER_KEY),
                )
                or ""
            ).strip()
            confirm_fallback_ids = normalize_provider_ids(
                settings.get(
                    "global_ai_review_confirm_fallback_provider_ids",
                    self.config.get(GLOBAL_AI_CONFIRM_FALLBACKS_KEY),
                )
            )
            if primary in fallback_ids:
                raise ValueError("AI 审核主模型不能出现在回退模型列表")
            if confirm_provider and (
                confirm_provider == primary or confirm_provider in fallback_ids
            ):
                raise ValueError("AI 二次确认模型不能与主模型或回退模型重复")
            if any(
                provider in {primary, *fallback_ids, confirm_provider}
                for provider in confirm_fallback_ids
            ):
                raise ValueError("AI 二次确认回退模型不能重复使用审核模型")
            settings["global_ai_review_provider_id"] = primary
            settings["global_ai_review_fallback_provider_ids"] = fallback_ids
            settings["global_ai_review_confirm_provider_id"] = confirm_provider
            settings[
                "global_ai_review_confirm_fallback_provider_ids"
            ] = confirm_fallback_ids
            if "global_ai_review_enabled" not in settings:
                settings["global_ai_review_enabled"] = bool(
                    settings.get(
                        "ai_review_enabled",
                        self.config.get(GLOBAL_AI_ENABLED_KEY, False),
                    )
                )
        self.config.update(settings)
        self._save_config()
        return await self.web_runtime_settings()

    @staticmethod
    def _qr_data_url(value: str) -> str:
        try:
            import qrcode
            from qrcode.image.svg import SvgPathImage
        except ImportError as exc:
            raise RuntimeError("AstrBot 缺少 qrcode 组件，无法生成登录二维码") from exc
        output = BytesIO()
        qrcode.make(
            value,
            image_factory=SvgPathImage,
            box_size=8,
            border=2,
        ).save(output)
        encoded = base64.b64encode(output.getvalue()).decode("ascii")
        return f"data:image/svg+xml;base64,{encoded}"

    async def web_bilibili_login_start(self) -> dict[str, Any]:
        now = time.monotonic()
        self._bilibili_logins = {
            key: login
            for key, login in self._bilibili_logins.items()
            if login.expires_at > now
        }
        login = await asyncio.to_thread(start_qr_login)
        self._bilibili_logins[login.qrcode_key] = login
        return {
            "qrcode_key": login.qrcode_key,
            "qr_image": await asyncio.to_thread(self._qr_data_url, login.url),
            "expires_in": max(0, int(login.expires_at - time.monotonic())),
        }

    async def web_bilibili_login_poll(self, qrcode_key: str) -> dict[str, Any]:
        login = self._bilibili_logins.get(qrcode_key)
        if login is None:
            raise LookupError("二维码登录已失效，请重新生成")
        status, cookie = await asyncio.to_thread(poll_qr_login, login)
        if status == "confirmed":
            self.config["bilibili_cookie"] = cookie
            self._save_config()
            self._bilibili_logins.pop(qrcode_key, None)
        elif status == "expired":
            self._bilibili_logins.pop(qrcode_key, None)
        return {"status": status, "bilibili_logged_in": status == "confirmed"}

    async def web_save_group(self, payload: dict[str, Any]) -> dict[str, Any]:
        group_openid = str(payload["group_openid"])
        entry = self._group_config(group_openid, required=True)
        self._update_web_group(entry, payload)
        self._save_config()
        return self._web_group(entry)

    @staticmethod
    def _update_web_group(
        entry: dict[str, Any],
        payload: dict[str, Any],
    ) -> None:
        mode = str(payload["mode"])
        entry.update(
            {
                "enabled": mode == "native",
                "uid_review_enabled": mode == "conditional",
                "whitelist_qq_numbers": str(payload["whitelist_qq_numbers"]),
                "uid_check_enabled": bool(payload["uid_check_enabled"]),
                "uid_exists_auto_approve": bool(payload["uid_exists_auto_approve"]),
                "approve_keywords": str(payload["approve_keywords"]),
                "reject_keywords": str(payload["reject_keywords"]),
                "condition_logic": str(payload["condition_logic"]),
                "fallback_action": str(payload["fallback_action"]),
                "scan_pending": bool(payload["scan_pending"]),
                "button_reject_reason": str(payload["button_reject_reason"]),
                "fallback_human_verify_enabled": bool(
                    payload["fallback_human_verify_enabled"]
                ),
                "moderation_enabled": bool(payload["moderation_enabled"]),
                "moderation_exempt_admins": bool(payload["moderation_exempt_admins"]),
                "member_blacklist": str(payload["member_blacklist"]),
                "member_whitelist": str(payload["member_whitelist"]),
                "blacklist_reply": str(payload["blacklist_reply"]),
                "blacklist_at_member": bool(payload["blacklist_at_member"]),
                "message_reject_keywords": str(payload["message_reject_keywords"]),
                "message_reject_reply": str(payload["message_reject_reply"]),
                "message_reject_at_member": bool(payload["message_reject_at_member"]),
                "image_keyword_review_enabled": bool(
                    payload["image_keyword_review_enabled"]
                ),
                "image_reject_keywords": str(payload["image_reject_keywords"]),
                "image_reject_reply": str(payload["image_reject_reply"]),
                "image_reject_at_member": bool(payload["image_reject_at_member"]),
                "bilibili_uids": str(payload["bilibili_uids"]),
                "bilibili_dynamic_enabled": bool(payload["bilibili_dynamic_enabled"]),
                "bilibili_live_enabled": bool(payload["bilibili_live_enabled"]),
                "keyword_replies": list(payload["keyword_replies"]),
            }
        )
        if payload.get("_legacy_media_fields_present", True):
            entry.update(
                {
                    "image_spam_enabled": bool(payload["image_spam_enabled"]),
                    "image_spam_count": int(payload["image_spam_count"]),
                    "image_spam_window_seconds": int(
                        payload["image_spam_window_seconds"]
                    ),
                    "image_spam_group_min_members": int(
                        payload["image_spam_group_min_members"]
                    ),
                    "image_spam_recall_count": int(
                        payload["image_spam_recall_count"]
                    ),
                    "image_spam_reply": str(payload["image_spam_reply"]),
                    "image_spam_at_member": bool(payload["image_spam_at_member"]),
                    "repeat_review_enabled": bool(payload["repeat_review_enabled"]),
                    "repeat_count": int(payload["repeat_count"]),
                    "repeat_window_seconds": int(
                        payload["repeat_window_seconds"]
                    ),
                    "repeat_mute_min_seconds": int(
                        payload["repeat_mute_min_seconds"]
                    ),
                    "repeat_mute_max_seconds": int(
                        payload["repeat_mute_max_seconds"]
                    ),
                    "repeat_reply": str(payload["repeat_reply"]),
                    "repeat_at_member": bool(payload["repeat_at_member"]),
                }
            )

    def _identity_items(
        self,
        kind: str,
        groups_by_id: dict[str, str],
    ) -> list[dict[str, Any]]:
        def created_at(item: dict[str, Any]) -> int:
            try:
                return int(item.get("created_at") or 0)
            except (TypeError, ValueError):
                return 0

        if kind == "bindings":
            items = []
            for binding in self._uid_bindings.values():
                item = dict(binding)
                groups = [str(value) for value in item.get("groups") or [] if value]
                members = item.get("members")
                if isinstance(members, dict):
                    # Older snapshots stored only the group -> member map.
                    # Rebuild the scope for display/search without rewriting
                    # the live binding until the normal state flush.
                    groups = list(
                        dict.fromkeys(
                            groups + [str(value) for value in members if value]
                        )
                    )
                item["groups"] = groups
                raw_group_names = item.get("group_names_by_id")
                group_names_by_id = (
                    {
                        str(key): str(value).strip()
                        for key, value in raw_group_names.items()
                        if str(key).strip() and str(value).strip()
                    }
                    if isinstance(raw_group_names, dict)
                    else {}
                )
                item["group_names"] = [
                    group_names_by_id.get(str(group_id))
                    or groups_by_id.get(str(group_id), str(group_id))
                    for group_id in groups
                ]
                items.append(item)

            def uid_key(item: dict[str, Any]) -> tuple[int, int, str]:
                uid = str(item.get("uid") or "")
                # Length + lexical order avoids converting attacker-controlled
                # arbitrary-length digits through Python's integer parser.
                return (0, len(uid), uid) if uid.isdigit() else (1, 0, uid)

            items.sort(key=uid_key)
            return items
        if kind == "suspicious":
            items = []
            for suspicious in self._suspicious_members.values():
                item = dict(suspicious)
                group_openid = str(item.get("group_openid") or "")
                item["group_name"] = item.get("group_name") or groups_by_id.get(
                    group_openid, ""
                )
                uid = str(
                    item.get("uid")
                    or item.get("bilibili_uid")
                    or self._uid_for_member(
                        group_openid, str(item.get("member_openid") or "")
                    )
                    or ""
                ).strip()
                if uid:
                    item["uid"] = uid
                    item["bilibili_uid"] = uid
                items.append(item)
            return sorted(items, key=created_at, reverse=True)
        if kind == "violations":
            items = []
            seen_ids: set[str] = set()
            normalized_changed = False
            for record in self._violation_records:
                normalized_changed = (
                    self._normalize_violation_record(record, seen_ids)
                    or normalized_changed
                )
                item = dict(record)
                item["group_name"] = item.get("group_name") or groups_by_id.get(
                    str(item.get("group_openid") or ""), ""
                )
                items.append(item)
            items.sort(key=created_at, reverse=True)
            if normalized_changed:
                self._violation_state_dirty = True
                self._schedule_violation_state_flush()
            return items
        raise ValueError("身份记录类型无效")

    @staticmethod
    def _identity_matches(item: dict[str, Any], query: str) -> bool:
        needle = query.casefold()
        fields = (
            "uid",
            "bilibili_uid",
            "username",
            "member_name",
            "identity",
            "member_openid",
            "action_member_openid",
            "qq_openid",
            "openid",
            "union_openid",
            "group_openid",
            "group_name",
            "group",
            "groups",
            "group_names",
            "members",
            "last_violation_group",
            "last_violation_reason",
            "last_violation_content",
            "reason",
            "rule",
            "category",
            "content",
            "message",
            "message_content",
            "message_summary",
        )
        values: list[Any] = [item.get(field) for field in fields]
        while values:
            value = values.pop()
            if isinstance(value, dict):
                values.extend(value.values())
            elif isinstance(value, (list, tuple, set)):
                values.extend(value)
            elif value is not None and needle in str(value).casefold():
                return True
        return False

    def _identity_groups_by_id(self) -> dict[str, str]:
        groups = {
            str(item.get("group_openid") or ""): str(item.get("group_name") or "")
            for item in (self.config.get("auto_review_groups") or [])
            if isinstance(item, dict)
            and str(item.get("group_openid") or "").strip()
            and str(item.get("group_name") or "").strip()
        }
        for binding in self._uid_bindings.values():
            raw_group_names = binding.get("group_names_by_id")
            if not isinstance(raw_group_names, dict):
                continue
            for group_openid, group_name in raw_group_names.items():
                group_openid = str(group_openid or "").strip()
                group_name = str(group_name or "").strip()
                if group_openid and group_name and not groups.get(group_openid):
                    groups[group_openid] = group_name
        for record in self._suspicious_members.values():
            group_openid = str(record.get("group_openid") or "").strip()
            group_name = str(record.get("group_name") or "").strip()
            if group_openid and group_name and not groups.get(group_openid):
                groups[group_openid] = group_name
        for record in self._violation_records:
            group_openid = str(record.get("group_openid") or "").strip()
            group_name = str(record.get("group_name") or "").strip()
            if group_openid and group_name and not groups.get(group_openid):
                groups[group_openid] = group_name
        return groups

    async def web_identities(self) -> dict[str, list[dict[str, Any]]]:
        groups_by_id = self._identity_groups_by_id()
        bindings = self._identity_items("bindings", groups_by_id)
        suspicious = self._identity_items("suspicious", groups_by_id)
        violations = self._identity_items("violations", groups_by_id)
        return {
            "bindings": bindings,
            "suspicious": suspicious,
            "violations": violations,
            "violation_records": violations,
        }

    async def web_identity_page(
        self,
        kind: str,
        query: str,
        page: int,
        page_size: int,
        review_status: str = "",
    ) -> dict[str, Any]:
        if kind not in {"bindings", "suspicious", "violations"}:
            raise ValueError("身份记录类型无效")
        if page < 1 or page_size not in {10, 20, 50}:
            raise ValueError("身份记录分页参数无效")
        query = str(query or "").strip()
        if len(query) > 256:
            raise ValueError("身份记录搜索词最多 256 个字符")
        review_status = str(review_status or "").strip()
        if review_status and (
            kind != "violations" or review_status not in VIOLATION_REVIEW_STATUSES
        ):
            raise ValueError("违规复核状态无效")
        items = self._identity_items(kind, self._identity_groups_by_id())
        if query:
            items = [item for item in items if self._identity_matches(item, query)]
        if review_status:
            items = [
                item for item in items if item.get("review_status") == review_status
            ]
        total = len(items)
        total_pages = max(1, (total + page_size - 1) // page_size)
        page = min(page, total_pages)
        start = (page - 1) * page_size
        return {
            "kind": kind,
            "items": items[start : start + page_size],
            "page": page,
            "page_size": page_size,
            "total": total,
            "total_pages": total_pages,
            "review_status": review_status,
        }

    async def web_violation_export(
        self, query: str, review_status: str = ""
    ) -> list[dict[str, Any]]:
        query = str(query or "").strip()
        if len(query) > 256:
            raise ValueError("身份记录搜索词最多 256 个字符")
        review_status = str(review_status or "").strip()
        if review_status and review_status not in VIOLATION_REVIEW_STATUSES:
            raise ValueError("违规复核状态无效")
        items = self._identity_items("violations", self._identity_groups_by_id())
        if query:
            items = [item for item in items if self._identity_matches(item, query)]
        if review_status:
            items = [
                item for item in items if item.get("review_status") == review_status
            ]
        return items

    async def web_review_violation(
        self, record_id: str, review_status: str
    ) -> dict[str, Any]:
        record_id = str(record_id or "").strip()
        review_status = str(review_status or "").strip()
        if not record_id or len(record_id) > 64:
            raise ValueError("违规记录 ID 无效")
        if review_status not in VIOLATION_REVIEW_STATUSES:
            raise ValueError("违规复核状态无效")
        seen_ids: set[str] = set()
        for record in self._violation_records:
            self._normalize_violation_record(record, seen_ids)
            if record.get("record_id") != record_id:
                continue
            record["review_status"] = review_status
            record["reviewed_at"] = int(time.time()) if review_status != "pending" else 0
            self._violation_state_dirty = True
            await self._save_state()
            return dict(record)
        raise LookupError("找不到该违规记录")

    async def web_delete_binding(self, uid: str) -> dict[str, str]:
        uid = str(uid or "").strip()
        if self._uid_bindings.pop(uid, None) is None:
            raise LookupError("找不到该 UID 绑定")
        for key, mapped_uid in tuple(self._uid_binding_members.items()):
            if mapped_uid == uid:
                self._uid_binding_members.pop(key, None)
        await self._save_state()
        return {"uid": uid}

    async def web_clear_suspicious(
        self,
        group_openid: str,
        member_openid: str,
    ) -> dict[str, str]:
        key = self._member_state_key(group_openid, member_openid)
        if self._suspicious_members.pop(key, None) is None:
            raise LookupError("找不到该待验证成员")
        for token, data in tuple(self._verification_tokens.items()):
            if (
                len(data) >= 3
                and str(data[1]) == group_openid
                and str(data[2]) == member_openid
            ):
                self._verification_tokens.pop(token, None)
                self._cancel_verification_recall(token)
        await self._save_state()
        return {"group_openid": group_openid, "member_openid": member_openid}

    async def web_batch_save(
        self,
        payloads: list[dict[str, Any]],
    ) -> list[str]:
        entries = [
            self._group_config(str(payload["group_openid"]), required=True)
            for payload in payloads
        ]
        for entry, payload in zip(entries, payloads, strict=True):
            self._update_web_group(entry, payload)
        self._save_config()
        return [str(payload["group_openid"]) for payload in payloads]

    async def web_sync_group(self, group_openid: str) -> dict[str, Any]:
        entry = self._group_config(group_openid, required=True)
        platform_id = str(entry.get("platform_id") or "")
        client = self._platform_clients().get(platform_id)
        if client is None:
            raise RuntimeError("请先在目标群发送 /审核设置 并点击绑定此群")
        message = await self._sync_group_config(
            client,
            group_openid,
            entry,
            platform_id,
        )
        result = self._web_group(entry)
        result["result"] = message
        return result

    async def web_batch_sync(self, group_openids: list[str]) -> list[dict[str, Any]]:
        results = []
        for group_openid in group_openids:
            try:
                await self.web_sync_group(group_openid)
            except (QQAPIError, TypeError, ValueError, RuntimeError) as exc:
                results.append(
                    {
                        "group_openid": group_openid,
                        "ok": False,
                        "error": str(exc)[:240],
                    }
                )
            except Exception:
                self.logger.exception("批量应用群审核配置失败：%s", group_openid)
                results.append(
                    {
                        "group_openid": group_openid,
                        "ok": False,
                        "error": "服务器处理失败，请查看 AstrBot 日志",
                    }
                )
            else:
                results.append({"group_openid": group_openid, "ok": True})
        return results

    async def web_delete_group(self, group_openid: str) -> dict[str, Any]:
        entry = self._group_config(group_openid, required=True)
        if (
            entry.get("enabled")
            or entry.get("uid_review_enabled")
            or entry.get("managed_strategy_id")
        ):
            raise RuntimeError("请先将审核方式改为关闭、应用成功后再移除")
        entries = self.config.get("auto_review_groups") or []
        self.config["auto_review_groups"] = [
            item for item in entries if item is not entry
        ]
        self._save_config()
        return {"group_openid": group_openid}

    @guarded
    async def auto_review_state(self, event: AstrMessageEvent):
        """查询当前群的两种自动审核状态。"""
        _, group_openid, _ = self._context(event)
        entry = self._group_config(group_openid)
        settings = self._condition_settings(entry)
        condition_enabled = settings["enabled"]
        condition_bound = bool(
            condition_enabled
            and entry
            and entry.get("platform_id")
            and not entry.get("managed_strategy_id")
            and not entry.get("enabled", False)
        )
        _, _, strategy = await self._auto_strategy(event, required=False)
        native_state = "未开启"
        if strategy is not None:
            native_state = "已开启" if strategy.get("is_enable") == "on" else "已停用"
        lines = [
            f"QQ 号码白名单：{native_state}",
            "条件审核："
            + (
                "已开启"
                if condition_bound
                else "待同步"
                if condition_enabled
                else "未开启"
            ),
            f"硬拒绝关键词：{len(settings.get('reject_keywords', []))} 个",
            "有效 UID 直接通过："
            + ("已开启" if settings.get("uid_exists_auto_approve") else "未开启"),
            f"通过关键词：{len(settings.get('approve_keywords', []))} 个",
            "条件组合："
            + ("全部满足" if settings.get("condition_logic") == "all" else "任一满足"),
            "条件审核平台绑定：" + ("已绑定" if condition_bound else "未绑定"),
        ]
        if strategy is not None:
            lines.extend(
                [
                    f"白名单人数：约 {self._value(strategy.get('whitelist_user_count'))}",
                    f"到期时间：{self._value(strategy.get('expire_at'))}",
                ]
            )
        yield event.plain_result("\n".join(lines))

    @guarded
    async def auto_review_enable(self, event: AstrMessageEvent, users: str):
        """为当前群开启 QQ 号码白名单自动审核。"""
        numbers = parse_qq_numbers(users)
        _, current_group, _ = self._context(event)
        self._ensure_native_mode(current_group)
        api, group_openid, strategy = await self._auto_strategy(
            event,
            required=False,
        )
        if strategy is None:
            strategy = await api.create_strategy(
                group_openids=[group_openid],
                is_enable="on",
                remark="AstrBot 自动审核",
            )
        else:
            await api.update_strategy(
                self._strategy_id(strategy),
                {"is_enable": "on"},
            )
        strategy_id = self._strategy_id(strategy)
        data = await api.update_whitelist(
            strategy_id,
            op="add",
            users=numbers,
        )
        scan_result = await self._scan_pending(api, strategy_id)
        self._record_whitelist_change(
            group_openid,
            strategy_id,
            add=numbers,
        )
        yield event.plain_result(
            "自动审核已开启，白名单人数约 "
            f"{self._value(data.get('whitelist_user_count'))}。"
            f"{scan_result}"
        )

    @guarded
    async def auto_review_add(self, event: AstrMessageEvent, users: str):
        """向当前群自动审核策略添加 QQ 号码。"""
        numbers = parse_qq_numbers(users)
        _, current_group, _ = self._context(event)
        self._ensure_native_mode(current_group)
        api, group_openid, strategy = await self._auto_strategy(
            event,
            required=True,
        )
        strategy_id = self._strategy_id(strategy)
        data = await api.update_whitelist(
            strategy_id,
            op="add",
            users=numbers,
        )
        scan_result = await self._scan_pending(api, strategy_id)
        self._record_whitelist_change(
            group_openid,
            strategy_id,
            add=numbers,
        )
        yield event.plain_result(
            "自动审核白名单已添加，当前约 "
            f"{self._value(data.get('whitelist_user_count'))} 人。"
            f"{scan_result}"
        )

    @guarded
    async def auto_review_remove(self, event: AstrMessageEvent, users: str):
        """从当前群自动审核策略移除 QQ 号码。"""
        numbers = parse_qq_numbers(users)
        _, current_group, _ = self._context(event)
        self._ensure_native_mode(current_group)
        api, group_openid, strategy = await self._auto_strategy(
            event,
            required=True,
        )
        strategy_id = self._strategy_id(strategy)
        data = await api.update_whitelist(
            strategy_id,
            op="del",
            users=numbers,
        )
        self._record_whitelist_change(
            group_openid,
            strategy_id,
            remove=numbers,
        )
        yield event.plain_result(
            "自动审核白名单已移除，当前约 "
            f"{self._value(data.get('whitelist_user_count'))} 人。"
        )

    @guarded
    async def auto_review_sync(
        self,
        event: AstrMessageEvent,
    ):
        """将当前群 WebUI 配置同步到 QQ 官方策略。"""
        _, group_openid, _ = self._context(event)
        entry = self._group_config(group_openid, required=True)
        result = await self._sync_group_config(
            self._client(event),
            group_openid,
            entry,
            str(event.get_platform_id()),
        )
        yield event.plain_result(f"配置已同步：{result}")

    @guarded
    async def auto_review_close(
        self,
        event: AstrMessageEvent,
    ):
        """删除当前群自动审核策略。"""
        api, group_openid, strategy = await self._auto_strategy(
            event,
            required=True,
        )
        await api.delete_strategy(self._strategy_id(strategy))
        self._clear_group_config(group_openid)
        entry = self._group_config(group_openid)
        if entry and entry.get("platform_id"):
            entry["platform_id"] = ""
            self._save_config()
        condition_enabled = self._condition_settings(entry)["enabled"]
        yield event.plain_result(
            "QQ 号码白名单策略及名单已删除。"
            + (
                "WebUI 中条件审核开关已保留，请同步后启用。"
                if condition_enabled
                else ""
            )
        )


def _register_group_command(key: str) -> None:
    """Give each action its own stable AstrBot handler, independent of its name."""
    command = COMMANDS[key]

    async def invoke(self, event: AstrMessageEvent):
        async for result in self.manage_command(event, expected_key=key):
            yield result

    invoke.__name__ = f"qq_command_{key}"
    invoke.__qualname__ = f"QQGroupAdmin.{invoke.__name__}"
    invoke.__doc__ = f"仅限 QQ 群主和群管理员。用法：{command.name} {command.usage}".rstrip()
    setattr(QQGroupAdmin, invoke.__name__, invoke)
    filter.event_message_type(
        filter.EventMessageType.GROUP_MESSAGE, priority=sys.maxsize
    )(invoke)
    filter.platform_adapter_type(QQ_PLATFORM_TYPES)(invoke)
    metadata = get_handler_or_create(invoke, EventType.AdapterMessageEvent)
    native = QQCommandFilter(key, metadata)
    metadata.event_filters.append(native)
    # AstrBot permissions can further restrict use. QQ's own role check always
    # runs in manage_command and ordinary members never receive a denial reply.
    filter.permission_type(filter.PermissionType.MEMBER, raise_error=False)(invoke)
    QQGroupAdmin.native_commands[key] = native


for _key in COMMANDS:
    _register_group_command(_key)
