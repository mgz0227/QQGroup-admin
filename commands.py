"""Names, argument syntax and per-command recall preferences for QQ groups."""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from typing import Any

COMMANDS_KEY = "qqgroup_admin_commands_v1"


@dataclass(frozen=True)
class Command:
    name: str
    usage: str = ""
    handler: str = ""  # An empty handler uses GroupManagement.run.


# Only these fixed keys can select an operation. User-provided names never
# become method names or regular expressions.
COMMANDS = {
    "kick": Command("踢出", "@成员"),
    "global_add": Command("全局拉黑", "@成员"),
    "global_del": Command("全局解黑", "<成员OpenID>"),
    "blacklist_add": Command("本群拉黑", "@成员"),
    "blacklist_del": Command("本群解黑", "@成员"),
    "mute": Command("禁言", "@成员 <60|30m|2h|7d>", "mute_member"),
    "unmute": Command("解禁", "@成员", "mute_remove"),
    "recall": Command("撤回", "<数量>|@成员 [数量]", "recall_recent_messages"),
    "settings": Command("黑名单设置", "[发言踢出开关 撤回开关 条数]"),
    "global_list": Command("全局黑名单", "[游标]"),
    "blacklist": Command("本群黑名单", "[游标]"),
    "recent": Command("最近发言", "[游标]"),
    "members": Command("群成员", "[游标]"),
    "member": Command("成员信息", "@成员"),
    "member_records": Command("成员记录", "@成员 [1-10]", "member_records"),
    "announcements": Command("群公告", "[游标]"),
    "at_all": Command("全体提醒", "<内容>"),
    "send_file": Command("上传群文件", "<URL> [文件名]", "upload_group_file"),
    "info": Command("群信息", handler="group_info"),
    "state": Command("机器人状态", handler="bot_state"),
    "joins": Command("申请列表", "[游标]", "join_list"),
    "review_settings": Command("审核设置", handler="review_settings"),
    "sync_panel": Command("同步指令面板", handler="sync_command_panel"),
    "mute_state": Command("禁言状态", handler="mute_state"),
    "mute_all": Command("全体禁言", handler="mute_all"),
    "unmute_all": Command("全体解禁", handler="unmute_all"),
    "review_state": Command("自动审核状态", handler="auto_review_state"),
    "review_enable": Command("自动审核开启", "<QQ号,...>", "auto_review_enable"),
    "review_add": Command("自动审核添加", "<QQ号,...>", "auto_review_add"),
    "review_remove": Command("自动审核移除", "<QQ号,...>", "auto_review_remove"),
    "review_sync": Command("自动审核同步", handler="auto_review_sync"),
    "review_close": Command("自动审核关闭", handler="auto_review_close"),
    "help": Command("群帮助", handler="help_command"),
}
DEFAULT_NAMES = {cmd.name: key for key, cmd in COMMANDS.items()}
DEFAULT_NAMES["踢人"] = "kick"
NAME = re.compile(r"[\u4e00-\u9fffA-Za-z0-9_-]{1,20}")
BOUNDARY = re.compile(r"$|\s|@|<@|<qqbot-at-")
MEMBER_COMMANDS = {
    "kick",
    "global_add",
    "global_del",
    "blacklist_add",
    "blacklist_del",
    "member",
    "member_records",
    "mute",
    "unmute",
    "recall",
}


class CommandSettings:
    def __init__(
        self, native: dict, rows: list | None = None, *, restoring: bool = False
    ):
        # AstrBot changes command names, aliases and switches in place at runtime.
        self._native = native
        self._custom: dict[str, str] = {}
        self._rows = {
            key: {
                "key": key,
                "default_name": cmd.name,
                "name": cmd.name,
                "recall_enabled": False,
                "recall_seconds": 10,
                "reply_recall": "inherit",
            }
            for key, cmd in COMMANDS.items()
        }
        if rows is None:
            return
        if not isinstance(rows, list) or len(rows) > len(COMMANDS):
            raise ValueError("指令列表格式有误，请刷新页面")
        seen = set()
        for row in rows:
            key = row.get("key") if isinstance(row, dict) else None
            if not isinstance(key, str) or key not in COMMANDS or key in seen:
                raise ValueError("指令不存在或重复，请刷新页面")
            seen.add(key)
            name = row.get("name")
            label = COMMANDS[key].name
            if (
                not isinstance(name, str)
                or not NAME.fullmatch(name)
                or not re.search(r"[\u4e00-\u9fffA-Za-z]", name)
            ):
                raise ValueError(
                    f"“{label}”的名称无效，请输入 1 至 20 个字符，至少含一个汉字或字母"
                )
            token = name.casefold()
            previous = DEFAULT_NAMES.get(token) or self._custom.get(token)
            if previous and previous != key:
                raise ValueError(f"“{name}”与“{COMMANDS[previous].name}”重名")
            if name != label:
                if not restoring and any(
                    other != key and trigger.casefold() == token
                    for trigger, other in self._triggers()
                ):
                    raise ValueError(f"“{name}”与 AstrBot 指令或别名重名")
                self._custom[token] = key
            enabled = row.get("recall_enabled")
            seconds = row.get("recall_seconds")
            mode = row.get("reply_recall", "inherit")
            if type(enabled) is not bool or mode not in ("on", "off", "inherit"):
                raise ValueError(f"“{label}”的撤回选项无效")
            if type(seconds) is not int or not 1 <= seconds <= 110:
                raise ValueError(f"“{label}”的撤回时间必须是 1 至 110 秒的整数")
            self._rows[key].update(
                name=name,
                recall_enabled=enabled,
                recall_seconds=seconds,
                reply_recall=mode,
            )
        if not restoring and seen != COMMANDS.keys():
            raise ValueError("指令列表不完整，请刷新后再保存")

    def export(self) -> dict:
        return {"commands": [row.copy() for row in self._rows.values()]}

    def name(self, key: str) -> str:
        row = self._rows[key]
        if row["name"] != row["default_name"]:
            return row["name"]
        return self._native[key].command_name

    def enabled(self, key: str) -> bool:
        return self._native[key].handler_md.enabled

    def _triggers(self):
        for key, command in self._native.items():
            yield command.command_name, key
            for alias in command.alias:
                yield alias, key
        yield from self._custom.items()

    def help_line(self, key: str) -> str:
        return f"/{self.name(key)} {COMMANDS[key].usage}".rstrip()

    def delays(self, key: str) -> tuple[int, int | None]:
        row = self._rows[key]
        delay = row["recall_seconds"]
        reply = {"on": delay, "off": 0, "inherit": None}[row["reply_recall"]]
        return delay if row["recall_enabled"] else 0, reply

    def match(self, text: str) -> tuple[str, str] | None:
        text = text.strip().removeprefix("/")
        # Native names can contain spaces. Match the longest complete name,
        # preserving the original spelling and spacing of its arguments.
        end = 0
        keys = set()
        for name, key in self._triggers():
            size = len(name)
            if not size or size < end or size > len(text):
                continue
            if text[:size].casefold() != name.casefold() or not BOUNDARY.match(
                text, size
            ):
                continue
            if size > end:
                keys.clear()
                end = size
            keys.add(key)
        # A later rename in AstrBot can collide with a saved WebUI shortcut.
        # Never guess which moderation operation the sender intended.
        if len(keys) != 1:
            return None
        key = keys.pop()
        if not self.enabled(key):
            return None
        args = text[end:].strip()
        if args.startswith(("@", "<@", "<qqbot-at-")) and key not in MEMBER_COMMANDS:
            return None
        if key in MEMBER_COMMANDS:
            # This only marks the position. The trusted QQ mentions array,
            # never an ID copied from the message body, supplies the target.
            args = re.sub(r"^<qqbot-at-user\b[^>]*>", "@", args, count=1)
        return key, args


class CommandPreferences:
    def __init__(self, plugin: Any):
        self.plugin = plugin
        self.current = CommandSettings(plugin.native_commands)
        self._lock = asyncio.Lock()

    async def load(self) -> None:
        saved = await self.plugin.get_kv_data(COMMANDS_KEY, {})
        try:
            if isinstance(saved, dict):
                self.current = CommandSettings(
                    self.plugin.native_commands, saved.get("commands"), restoring=True
                )
        except ValueError as exc:
            self.plugin.logger.warning("指令配置无效，使用默认值：%s", exc)

    async def save(self, payload: Any) -> dict:
        if not isinstance(payload, dict) or not isinstance(
            payload.get("commands"), list
        ):
            raise TypeError("请提交完整的指令设置")
        updated = CommandSettings(self.plugin.native_commands, payload["commands"])
        async with self._lock:
            await self.plugin.put_kv_data(COMMANDS_KEY, updated.export())
            self.current = updated
        return updated.export()
