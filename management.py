"""Shared operations for the AstrBot admin commands and the authenticated plugin page."""

from __future__ import annotations

import asyncio
import re
import time
from collections import OrderedDict, deque
from typing import Any

from .qq_api import QQAPIError, QQGroupAPI
from .review import verification_text

BLOCKLIST_KEY = "qqgroup_admin_blocklist_v1"
READS = {
    "info",
    "state",
    "members",
    "member",
    "recent",
    "announcements",
    "joins",
    "blacklist",
    "global_list",
    "mute_state",
}
WRITES = {
    "blacklist_add",
    "blacklist_del",
    "global_add",
    "global_del",
    "settings",
    "kick",
    "mute",
    "unmute",
    "recall",
    "at_all",
    "send_file",
    "sync_panel",
    "approve",
    "decline",
}


def _number(value: Any, maximum: int) -> int:
    if type(value) is not int or not 1 <= value <= maximum:
        raise ValueError(f"请输入 1 到 {maximum} 之间的整数")
    return value


def _page(rows: list, cursor: str, key: str = "members") -> dict:
    if cursor and not re.fullmatch(r"[0-9]{1,6}", cursor):
        raise ValueError("分页位置无效，请刷新")
    start = int(cursor or 0)
    end = start + 20
    return {key: rows[start:end], "next_cursor": str(end) if end < len(rows) else ""}


class GroupManagement:
    def __init__(self, plugin: Any):
        self.plugin = plugin
        self.settings = {
            "kick_enabled": False,
            "recall_enabled": True,
            "recall_count": 5,
        }
        self.records: dict[str, dict] = {}
        self._unions: dict[str, str] = {}
        self._lock = asyncio.Lock()
        self._known: OrderedDict[tuple[str, str], dict] = OrderedDict()
        self._removals: deque[float] = deque()
        self._pending: set[tuple[str, str]] = set()

    def _index(self):
        self._unions = {
            row["union_openid"].casefold(): key
            for key, row in self.records.items()
            if isinstance(row.get("union_openid"), str) and row["union_openid"]
        }

    def load(self, data: Any):
        if not isinstance(data, dict):
            return
        settings = data.get("settings")
        if isinstance(settings, dict):
            for key in ("kick_enabled", "recall_enabled"):
                if isinstance(settings.get(key), bool):
                    self.settings[key] = settings[key]
            count = settings.get("recall_count")
            if type(count) is int and 1 <= count <= 20:
                self.settings["recall_count"] = count
        records = data.get("records")
        if isinstance(records, dict):
            self.records = {
                key: row
                for key, row in records.items()
                if isinstance(row, dict)
                and isinstance(key, str)
                and key
                and isinstance(row.get("member_openid"), str)
                and key == row["member_openid"].casefold()
                and isinstance(row.get("group_openid"), str)
                and row["group_openid"]
                and isinstance(row.get("union_openid", ""), str)
            }
            self._index()

    def observe(self, group: str, member: str, author: dict, *, spoken=False):
        if not member:
            return
        key = (group, member.casefold())
        previous = self._known.pop(key, {})
        self._known[key] = {
            "member_openid": member,
            "member_role": author.get("member_role")
            or previous.get("member_role", "member"),
            "bot": author.get("bot", previous.get("bot", False)) is True,
            "username": str(
                author.get("member_nickname")
                or author.get("username")
                or previous.get("username", "")
            )[:120],
            "union_openid": str(
                author.get("union_openid") or previous.get("union_openid", "")
            )[:128],
            "seen": time.monotonic() if spoken else previous.get("seen", 0),
        }
        if len(self._known) > 4000:
            self._known.popitem(last=False)

    def _identity(self, group: str, member: str) -> dict:
        row = self._known.get((group, member.casefold()), {})
        uid = self.plugin._uid_binding_members.get((group, member))
        binding = self.plugin._uid_bindings.get(uid, {})
        if not row.get("union_openid") and not binding:
            # A moderator may have opened a historical violation after a reload.
            binding = next(
                (
                    v
                    for v in reversed(self.plugin._violation_records)
                    if v.get("group_openid") == group
                    and v.get("member_openid") == member
                    and v.get("union_openid")
                ),
                {},
            )
        return {
            "member_openid": member,
            "username": row.get("username") or binding.get("username", ""),
            "union_openid": row.get("union_openid") or binding.get("union_openid", ""),
            "group_openid": group,
        }

    def match(self, group: str, member: str, union: str = "") -> str:
        if not self.records:
            return ""
        key = member.casefold()
        uid = self.plugin._uid_binding_members.get((group, member))
        binding = self.plugin._uid_bindings.get(uid, {})
        union = union or self._known.get((group, key), {}).get("union_openid", "")
        union = union or binding.get("union_openid", "")
        if union and union.casefold() in self._unions:
            return self._unions[union.casefold()]
        if key in self.records:
            recorded = self.records[key].get("union_openid")
            return "" if union and recorded else key
        # Use only current, verified group/member pairs. A UID typed in an
        # application or reassigned after unbinding cannot identify the user.
        pairs = binding.get("members")
        if not isinstance(pairs, dict):
            return ""
        for source, other in pairs.items():
            other_key = str(other).casefold()
            record = self.records.get(other_key)
            if record and record.get("group_openid") == source:
                if (
                    union
                    and record.get("union_openid")
                    and record["union_openid"].casefold() != union.casefold()
                ):
                    continue
                return other_key
        return ""

    async def _update(self, group: str, action: str, ids: list[str], payload: dict):
        async with self._lock:
            records = self.records.copy()
            settings = self.settings.copy()
            if action == "settings":
                for key in ("kick_enabled", "recall_enabled"):
                    if not isinstance(payload.get(key), bool):
                        raise TypeError("请明确设置自动踢出和撤回开关")
                    settings[key] = payload[key]
                settings["recall_count"] = _number(payload.get("recall_count"), 20)
            else:
                unions = self._unions.copy()
                removed_unions = set()
                for member in ids:
                    row = self._identity(group, member)
                    union = str(row["union_openid"] or "").casefold()
                    key = unions.get(union) or self.match(group, member, union)
                    if action == "global_del":
                        old = records.pop(key or member.casefold(), None)
                        if old and old.get("union_openid"):
                            removed_unions.add(old["union_openid"].casefold())
                    elif not key:
                        key = member.casefold()
                        if key in records:
                            raise ValueError(
                                "该成员的联合身份与原记录冲突，请先核对黑名单"
                            )
                        records[key] = {**row, "banned_at": int(time.time())}
                    elif union and not records[key].get("union_openid"):
                        # Preserve the original group and member as the storage key.
                        records[key] = {
                            **records[key],
                            "union_openid": row["union_openid"],
                        }
                    if union and action == "global_add":
                        unions[union] = key
                if removed_unions:
                    records = {
                        key: row
                        for key, row in records.items()
                        if row.get("union_openid", "").casefold() not in removed_unions
                    }
                if len(records) > 10_000:
                    raise ValueError("全局黑名单最多 10000 人")
            await self.plugin.put_kv_data(
                BLOCKLIST_KEY, {"records": records, "settings": settings}
            )
            self.records, self.settings = records, settings
            self._index()

    async def learn_union(self, member: str, union: str):
        key = member.casefold()
        row = self.records.get(key)
        if not union or not row or row.get("union_openid"):
            return
        async with self._lock:
            if self.records.get(key) is not row:
                return
            records = {**self.records, key: {**row, "union_openid": union}}
            await self.plugin.put_kv_data(
                BLOCKLIST_KEY, {"records": records, "settings": self.settings}
            )
            self.records = records
            self._index()

    async def remove(self, api: QQGroupAPI, group: str, ids: list[str]) -> str:
        keys = {(group, member.casefold()) for member in ids}
        if self._pending.intersection(keys):
            return "正在执行踢出，未重复请求"
        now = time.monotonic()
        while self._removals and self._removals[0] <= now - 60:
            self._removals.popleft()
        if len(self._removals) >= 30:
            return "踢出未执行，已达到每分钟 30 次的限制"
        self._pending.update(keys)
        self._removals.append(now)
        try:
            await api.remove_members(group, ids)
            return f"已踢出 {len(ids)} 人"
        except QQAPIError as exc:
            self.plugin.logger.warning("移除群成员失败：group=%s error=%s", group, exc)
            return f"踢出失败：{exc}"
        finally:
            self._pending.difference_update(keys)

    def messages(self, group: str, ids: list[str], current: str = "") -> list[str]:
        # Interleave members so one prolific sender cannot exhaust the batch.
        messages = [current] if current else []
        count = self.settings["recall_count"]
        rows = [
            self.plugin._moderation.newest_message_ids(
                group,
                count - len(messages),
                member_openid=member,
                exclude_message_id=current,
            )
            for member in ids
        ]
        for index in range(count):
            messages.extend(row[index] for row in rows if index < len(row))
        return list(dict.fromkeys(messages))[:50]

    async def run(self, group: str, payload: dict, *, event=None) -> dict:
        entry = self.plugin._group_config(group, required=True)
        platform = entry.get("platform_id")
        if not platform or (event and event.get_platform_id() != platform):
            raise ValueError("请先在当前机器人绑定目标群")
        action = payload.get("action")
        if not isinstance(action, str) or action not in READS | WRITES:
            raise ValueError("不支持的群管操作")
        if event is None and action in WRITES and payload.get("confirmed") is not True:
            raise ValueError("请先确认群管操作")
        cursor = payload.get("cursor", "")
        if not isinstance(cursor, str) or len(cursor) > 2048:
            raise ValueError("分页游标无效")
        ids = payload.get("member_openids", [])
        if (
            not isinstance(ids, list)
            or len(ids) > 20
            or any(
                not isinstance(item, str)
                or not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", item)
                or item.casefold() in {"all", "everyone"}
                for item in ids
            )
        ):
            raise ValueError("请提供有效的成员 OpenID，每次最多 20 人")
        ids = list(dict.fromkeys(ids))
        if action in {"member", "approve", "decline"} and len(ids) != 1:
            raise ValueError("请选择一名成员")
        if (
            action
            in WRITES - {"settings", "at_all", "recall", "send_file", "sync_panel"}
            and not ids
        ):
            raise ValueError("请指定成员")
        if action in {"kick", "global_add", "blacklist_add", "mute"}:
            sender = self.plugin._context(event)[2].casefold() if event else ""
            for member in ids:
                if member.casefold() == sender:
                    raise ValueError("不能对自己执行该操作")
                known = self._known.get((group, member.casefold()), {})
                if known.get("bot") or known.get("member_role") in {"admin", "owner"}:
                    raise ValueError("请选择普通群成员，不能操作群主、管理员或机器人")
        if action == "recent":
            cutoff = time.monotonic() - 120
            rows = [
                row
                for (source, _), row in reversed(self._known.items())
                if source == group and row["seen"] and row["seen"] >= cutoff
            ]
            return _page(rows, cursor)
        if action == "global_list":
            names = {
                e["group_openid"]: e.get("group_name")
                for e in self.plugin.config["auto_review_groups"]
                if isinstance(e, dict) and e.get("group_openid")
            }
            page = _page(list(reversed(self.records.values())), cursor)
            page["members"] = [
                dict(
                    row,
                    source_group=names.get(row["group_openid"]) or row["group_openid"],
                )
                for row in page["members"]
            ]
            return {**page, **self.settings}
        if action in {"blacklist", "blacklist_add", "blacklist_del"}:
            previous = entry.get("member_blacklist", "")
            users = self.plugin._web._member_list(previous, "本群黑名单").splitlines()
            if action == "blacklist":
                return _page(
                    [{"member_openid": item} for item in users], cursor, "users"
                )
            if action == "blacklist_add":
                users.extend(ids)
            else:
                removed = {item.casefold() for item in ids}
                users = [item for item in users if item.casefold() not in removed]
            value = self.plugin._web._member_list("\n".join(users), "本群黑名单")
            entry["member_blacklist"] = value
            try:
                self.plugin._save_config()
            except Exception:
                entry["member_blacklist"] = previous
                raise
            return {
                "member_blacklist": value,
                "message": f"本群黑名单已保存，共 {len(value.splitlines())} 人",
            }
        if action in {"settings", "global_add", "global_del"}:
            await self._update(group, action, ids, payload)
            if action == "settings":
                return {**self.settings, "message": "全局黑名单联动设置已保存"}
            summary = f"全局黑名单已保存，共 {len(self.records)} 人"
            if action == "global_del":
                return {"message": summary}

        try:
            if event:
                api = self.plugin._api(event)
            else:
                client = self.plugin._platform_clients().get(platform)
                if client is None:
                    raise RuntimeError("对应的 QQ 机器人未连接")
                api = QQGroupAPI(client)
        except RuntimeError:
            if action == "global_add":
                return {"message": summary + "。机器人离线，未踢出成员或撤回消息"}
            raise
        if action == "send_file":
            url = self.plugin._web._text(
                payload.get("url"), "文件链接", 2048, required=True
            )
            name = self.plugin._web._text(payload.get("file_name", ""), "文件名", 255)
            await api.upload_group_file(group, url, file_name=name)
            return {"message": "已发送群文件"}
        if action == "sync_panel":
            return {"message": await self.plugin._sync_command_panel(api)}
        if action == "state":
            return await api.get_bot_state(group)
        if action == "info":
            return {**await api.get_group_info(group), "group_openid": group}
        if action == "mute_state":
            return await api.get_mute_state(group)
        if action == "announcements":
            return await api.list_announcements(group, cursor=cursor)
        if action in {"members", "member"}:
            result = (
                await api.get_member(group, ids[0])
                if action == "member"
                else await api.list_members(group, cursor=cursor)
            )
            for row in [result] if action == "member" else result.get("members", []):
                self.observe(group, row.get("member_openid"), row)
            return result
        if action == "joins":
            result = await api.list_join_requests(group, cursor=cursor, limit=20)
            requests = []
            for item in result.get("list") or []:
                member = item.get("member_openid")
                if member and item.get("join_request_id"):
                    token = self.plugin._approval_token(
                        group, member, item["join_request_id"], request=item
                    )
                    requests.append(
                        {
                            **item,
                            "join_request_id": token,
                            "answer": verification_text(item),
                        }
                    )
            return {"requests": requests, "next_cursor": result.get("next_cursor", "")}
        if action in {"approve", "decline"}:
            self.plugin._cleanup_tokens()
            token = payload.get("join_request_id")
            approval = self.plugin._approval_tokens.get(token)
            if not approval or approval[1:3] != (group, ids[0]):
                raise ValueError("申请已变化，请刷新后再操作")
            request = self.plugin._approval_contexts.get(token)
            request_id = approval[3]
            await self.plugin._approve_request(
                api,
                group,
                ids[0],
                request_id,
                op=action,
                token=token,
                reject_reason=str(entry.get("button_reject_reason") or "管理员拒绝")
                if action == "decline"
                else "",
            )
            if action == "approve":
                try:
                    await self.plugin._send_welcome_messages(
                        api.client, group, ids[0], request=request
                    )
                except Exception as exc:  # noqa: BLE001 - approval already committed
                    self.plugin.logger.warning("审批后发送欢迎消息失败：%s", exc)
                    return {"message": "已通过申请，欢迎消息发送失败"}
            else:
                self.plugin._forget_welcome_request(group, ids[0])
            return {"message": "已通过申请" if action == "approve" else "已拒绝申请"}
        if action in {"kick", "global_add"}:
            results = [summary] if action == "global_add" else []
            # Explicit global bans remove the target here. kick_enabled only
            # controls automatic removal on later messages in bound groups.
            results.append(await self.remove(api, group, ids))
            if self.settings["recall_enabled"]:
                messages = self.messages(group, ids)
                failed = await self.plugin._recall_messages(api, group, messages)
                results.append(
                    f"缓存 {len(messages)} 条，撤回成功 {len(messages) - len(failed)} 条，失败 {len(failed)} 条"
                )
            return {"message": "。".join(results)}
        if action == "recall":
            if len(ids) > 1:
                raise ValueError("撤回只支持单人或本群")
            count = _number(payload.get("count"), 20)
            messages = self.plugin._moderation.newest_message_ids(
                group, count, member_openid=ids[0] if ids else ""
            )
            failed = await self.plugin._recall_messages(api, group, messages)
            return {
                "message": f"缓存 {len(messages)} 条，撤回成功 {len(messages) - len(failed)} 条，失败 {len(failed)} 条"
            }
        if action in {"mute", "unmute"}:
            await self.plugin._mute_members(
                api,
                group,
                ids,
                str(_number(payload.get("seconds"), 2592000))
                if action == "mute"
                else "",
            )
            return {
                "message": f"已{'禁言' if action == 'mute' else '解禁'} {len(ids)} 人"
            }
        if action == "at_all":
            text = self.plugin._web._text(
                payload.get("content"), "提醒内容", 800, required=True, multiline=True
            )
            if re.search(r"<\s*(?:qqbot-|@)|@everyone", text, re.IGNORECASE):
                raise ValueError("提醒内容不能包含额外的提醒标签")
            await self.plugin._send_group_text(
                api.client,
                group,
                "<qqbot-at-everyone /> " + text,
                message_id=str(event.message_obj.message_id) if event else "",
                msg_seq=self.plugin._next_outbound_message_seq(),
            )
            return {"message": "全体提醒已发送"}
        raise ValueError("不支持的群管操作")
