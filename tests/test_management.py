import asyncio
import unittest
from unittest.mock import AsyncMock, Mock, call, patch

if __package__:
    from . import test_main as suite
else:
    import test_main as suite


class ManagementPageTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.plugin, self.client = suite.PluginFlowTest().plugin()
        self.plugin._platform_clients = lambda: {"platform-1": self.client}
        self.plugin.context.register_web_api = Mock()
        self.plugin._web.register_routes()
        routes = self.plugin.context.register_web_api.call_args_list
        [(path, self.route, methods, _)] = [
            route.args for route in routes if route.args[0].endswith("/manage")
        ]
        self.assertEqual(path, "/astrbot_plugin_qqgroup_admin/manage")
        self.assertEqual(methods, ["POST"])
        self.plugin._web._payload = AsyncMock()
        self.request = self.enterContext(
            patch.object(suite.module.QQGroupAPI, "_request", new_callable=AsyncMock)
        )

    async def manage(self, action, *, error=None, **payload):
        self.plugin._web._payload.return_value = {
            "group_openid": "group-1",
            "action": action,
            **payload,
        }
        response = await self.route()
        if error:
            self.assertEqual(response[1], error, response)
            return response[0]
        self.assertIsInstance(response, dict, response)
        self.assertTrue(response["ok"])
        return response["data"]

    async def test_bound_group_and_explicit_confirmation_required(self):
        await self.manage("info", group_openid="unknown", error=400)
        await self.manage("unknown", error=400)
        await self.manage("kick", member_openids=["member"], error=400)
        await self.manage("kick", member_openids=["member"], confirmed=1, error=400)
        for ids in ([], "member", ["all"], ["bad/id"], ["x"] * 21):
            await self.manage("kick", member_openids=ids, confirmed=True, error=400)
        await self.manage(
            "mute", member_openids=["a"], seconds=True, confirmed=True, error=400
        )
        await self.manage("recall", count=21, confirmed=True, error=400)
        await self.manage("settings", kick_enabled="true", confirmed=True, error=400)
        self.request.assert_not_awaited()
        self.assertFalse(self.plugin.management.settings["kick_enabled"])

    async def test_member_pages_protect_privileged_accounts(self):
        rows = [
            {"member_openid": "a", "member_role": "admin"},
            {"member_openid": "b", "member_role": "owner"},
            {"member_openid": "c", "bot": True},
        ]
        self.request.return_value = {"members": rows, "next_cursor": "next"}
        result = await self.manage("members", cursor="abc")
        self.assertEqual(result, self.request.return_value)
        self.request.assert_awaited_once_with(
            "GET", "/v2/groups/group-1/members?cursor=abc"
        )
        for row in rows:
            for action in ("kick", "global_add"):
                await self.manage(
                    action,
                    member_openids=["user", row["member_openid"]],
                    confirmed=True,
                    error=400,
                )
        self.assertFalse(self.plugin.management.records)
        self.request.assert_awaited_once()
        self.request.return_value = {"member_openid": "d", "username": "甲"}
        self.assertEqual(
            (await self.manage("member", member_openids=["d"]))["username"], "甲"
        )
        self.assertEqual((await self.manage("recent"))["members"], [])
        self.plugin.management.observe("group-1", "d", {}, spoken=True)
        self.plugin.management.observe("other", "e", {}, spoken=True)
        self.assertEqual(
            [r["member_openid"] for r in (await self.manage("recent"))["members"]],
            ["d"],
        )

    async def test_announcement_and_group_reads(self):
        for action, endpoint, data in (
            (
                "state",
                "bot_state",
                {"admin_permissions": [{"permission": "remove_member"}]},
            ),
            ("info", "info", {"group_openid": "group-1", "group_name": "测试群"}),
            (
                "mute_state",
                "restrict_chat_setting",
                {"global_rule": {"mode": "always"}},
            ),
            (
                "announcements",
                "announces?cursor=next&limit=10",
                {
                    "announces": [{"type": "instruction", "content": "欢迎"}],
                    "next_cursor": "after",
                },
            ),
        ):
            self.request.return_value = data
            self.assertEqual(await self.manage(action, cursor="next"), data)
            self.request.assert_awaited_with("GET", f"/v2/groups/group-1/{endpoint}")

    async def test_approval_without_welcome_is_bound_to_request(self):
        self.plugin.config[suite.module.WELCOME_RULES_KEY] = []
        self.request.return_value = {
            "list": [
                {
                    "member_openid": "a",
                    "join_request_id": "request-1",
                    "verify_info": {"verify_message": "答案"},
                }
            ]
        }
        row = (await self.manage("joins"))["requests"][0]
        self.assertEqual(row["answer"], "答案")
        token = row["join_request_id"]
        self.assertNotEqual(token, "request-1")
        check = {"confirmed": True, "join_request_id": token}
        await self.manage("approve", member_openids=["other"], **check, error=400)
        await self.manage("approve", member_openids=["a"], **check)
        await self.manage("approve", member_openids=["a"], **check, error=400)
        self.assertEqual(self.request.await_count, 2)
        self.request.assert_awaited_with(
            "POST",
            "/v2/groups/group-1/approval_join_request/a",
            body={"op": "approve", "join_request_id": "request-1"},
        )
        self.assertEqual(self.client.api.messages, [])

    async def test_decline_uses_group_reason(self):
        token = self.plugin._approval_token("group-1", "a", "request-1")
        await self.manage(
            "decline", member_openids=["a"], join_request_id=token, confirmed=True
        )
        self.request.assert_awaited_once_with(
            "POST",
            "/v2/groups/group-1/approval_join_request/a",
            body={
                "op": "decline",
                "join_request_id": "request-1",
                "reject_reason": "管理员拒绝",
            },
        )
        self.assertNotIn(token, self.plugin._approval_tokens)

    async def test_queued_approval_rechecks_token_before_calling_qq(self):
        token = self.plugin._approval_token("group-1", "a", "request-1")
        async with self.plugin._approval_lock:
            pending = asyncio.create_task(
                self.manage(
                    "approve",
                    member_openids=["a"],
                    join_request_id=token,
                    confirmed=True,
                    error=400,
                )
            )
            await asyncio.sleep(0)
            self.plugin._forget_request_tokens("group-1", "request-1")
        await pending
        self.request.assert_not_awaited()

    async def test_local_list_and_global_records_are_independent(self):
        targets = {"member_openids": ["a", "b", "b"], "confirmed": True}
        await self.manage("blacklist_add", **targets)
        await self.manage("blacklist_del", member_openids=["a"], confirmed=True)
        await self.manage(
            "settings",
            kick_enabled=False,
            recall_enabled=False,
            recall_count=3,
            confirmed=True,
        )
        self.request.return_value = {"remove_members_result": "success"}
        self.plugin._moderation.record_message("group-1", "a", "recent", "member")
        result = await self.manage("global_add", **targets)
        self.assertIn("已踢出 2 人", result["message"])
        restored = suite.module.GroupManagement(self.plugin)
        restored.load(self.plugin._kv[suite.module.BLOCKLIST_KEY])
        self.assertEqual(set(restored.records), {"a", "b"})
        self.assertFalse(restored.settings["recall_enabled"])
        self.assertEqual(restored.settings["recall_count"], 3)
        await self.manage("global_del", **targets)
        self.assertEqual((await self.manage("global_list"))["members"], [])
        self.assertEqual(
            (await self.manage("blacklist"))["users"], [{"member_openid": "b"}]
        )
        self.request.assert_awaited_once_with(
            "POST",
            "/v2/groups/group-1/batch_remove_members",
            body={"member_openids": ["a", "b"]},
        )

    async def test_global_add_kicks_now_and_respects_later_kick_switch(self):
        self.plugin.config["auto_review_groups"].append(
            {"group_openid": "other", "platform_id": "platform-1"}
        )
        self.plugin.management.observe("group-1", "first", {"union_openid": "u"})
        self.assertFalse(self.plugin.management.settings["kick_enabled"])

        async def verify_saved_before_kick(*_args, **_kwargs):
            self.assertIn(
                "first", self.plugin._kv[suite.module.BLOCKLIST_KEY]["records"]
            )
            return {"remove_members_result": "success"}

        self.request.side_effect = verify_saved_before_kick
        result = await self.manage(
            "global_add", member_openids=["first"], confirmed=True
        )
        self.assertIn("已踢出 1 人", result["message"])
        self.request.assert_awaited_once_with(
            "POST",
            "/v2/groups/group-1/batch_remove_members",
            body={"member_openids": ["first"]},
        )
        self.request.reset_mock(side_effect=True)
        event = self.message("second", "other", "new", "u")
        await self.plugin.audit_group_message(event)
        self.assertTrue(event.stopped)
        self.request.assert_awaited_once_with("DELETE", "/v2/groups/other/messages/new")

    async def test_offline_global_add_keeps_record_and_reports_no_kick(self):
        self.plugin._platform_clients = dict
        result = await self.manage("global_add", member_openids=["a"], confirmed=True)
        self.assertIn("已保存", result["message"])
        self.assertIn("未踢出", result["message"])
        self.plugin._client = Mock(side_effect=RuntimeError("客户端离线"))
        result = await self.plugin.management.run(
            "group-1",
            {"action": "global_add", "member_openids": ["b"], "confirmed": True},
            event=suite.FakeEvent(self.client),
        )
        self.assertIn("已保存", result["message"])
        self.assertIn("未踢出", result["message"])
        self.assertEqual(set(self.plugin.management.records), {"a", "b"})
        self.request.assert_not_awaited()

    async def test_failed_save_does_not_change_active_lists(self):
        self.plugin.put_kv_data = AsyncMock(side_effect=RuntimeError("保存失败"))
        self.plugin.config.save_config = Mock(side_effect=RuntimeError("保存失败"))
        for action in ("global_add", "blacklist_add"):
            await self.manage(action, member_openids=["a"], confirmed=True, error=409)
        self.assertEqual((await self.manage("blacklist"))["users"], [])
        self.assertEqual((await self.manage("global_list"))["members"], [])
        self.request.assert_not_awaited()

    async def test_global_add_keeps_record_when_qq_rejects_kick(self):
        await self.manage(
            "settings",
            kick_enabled=False,
            recall_enabled=True,
            recall_count=1,
            confirmed=True,
        )
        for member, message in (("a", "old"), ("a", "new"), ("b", "other")):
            self.plugin._moderation.record_message("group-1", member, message, "member")
        self.request.side_effect = [suite.module.QQAPIError(err_code=40103012), None]
        result = await self.manage("global_add", member_openids=["a"], confirmed=True)
        self.assertIn("40103012", result["message"])
        self.assertNotIn("已踢出", result["message"])
        self.assertEqual(
            (await self.manage("global_list"))["members"][0]["member_openid"], "a"
        )
        self.assertEqual(
            self.request.await_args_list,
            [
                call(
                    "POST",
                    "/v2/groups/group-1/batch_remove_members",
                    body={"member_openids": ["a"]},
                ),
                call("DELETE", "/v2/groups/group-1/messages/new"),
            ],
        )

    async def test_batch_kick_and_manual_recall(self):
        await self.manage(
            "settings",
            kick_enabled=False,
            recall_enabled=False,
            recall_count=2,
            confirmed=True,
        )
        self.plugin._moderation.record_message("group-1", "a", "latest", "member")
        self.request.return_value = {"remove_members_result": "success"}
        await self.manage("kick", member_openids=["a", "a", "b"], confirmed=True)
        self.request.assert_awaited_once_with(
            "POST",
            "/v2/groups/group-1/batch_remove_members",
            body={"member_openids": ["a", "b"]},
        )
        await self.manage("recall", count=1, member_openids=["a"], confirmed=True)
        self.request.assert_awaited_with("DELETE", "/v2/groups/group-1/messages/latest")
        self.assertEqual(self.plugin._moderation.newest_message_ids("group-1"), [])

    async def test_batch_mute_updates_existing_member_and_unmutes(self):
        self.request.return_value = {"members": [{"member_openid": "a"}]}
        targets = {"member_openids": ["a", "b"], "confirmed": True}
        await self.manage("mute", seconds=60, **targets)
        members = self.request.await_args.kwargs["body"]["members"]
        self.assertEqual([row["op"] for row in members], ["update", "add"])
        self.assertTrue(all(row["mute_expire_at"] for row in members))
        await self.manage("unmute", **targets)
        self.request.assert_awaited_with(
            "POST",
            "/v2/groups/group-1/restrict_chat_setting",
            body={
                "members": [
                    {"member_openid": member, "op": "del", "mute_expire_at": ""}
                    for member in ["a", "b"]
                ]
            },
        )

    async def test_confirmed_file_and_panel_actions(self):
        url = "https://example.org/demo.pdf"
        await self.manage("send_file", url=url, error=400)
        await self.manage("send_file", url="file:///local", confirmed=True, error=400)
        await self.manage("sync_panel", error=400)
        self.request.assert_not_awaited()
        await self.manage("send_file", url=url, confirmed=True)
        self.request.assert_awaited_once_with(
            "POST",
            "/v2/groups/group-1/files",
            body={"file_type": 4, "url": url, "srv_send_msg": True},
        )
        self.plugin._sync_command_panel = AsyncMock(return_value="已同步")
        self.assertEqual(
            (await self.manage("sync_panel", confirmed=True))["message"], "已同步"
        )
        self.plugin._sync_command_panel.assert_awaited_once()

    async def test_at_all_has_one_official_tag(self):
        for content in ("", "<qqbot-at-everyone />", "@everyone", "<@all>"):
            await self.manage("at_all", content=content, confirmed=True, error=400)
        await self.manage("at_all", content="请阅读公告", confirmed=True)
        [sent] = self.client.api.messages
        self.assertEqual(sent["group_openid"], "group-1")
        self.assertEqual(sent["content"], "<qqbot-at-everyone /> 请阅读公告")

    async def command(self, text, mentions=None):
        event = suite.FakeEvent(self.client, text)
        event.message_obj.raw_message.mentions = mentions or []
        event.message_obj.raw_message.author.member_role = "admin"
        self.command_index = getattr(self, "command_index", 0) + 1
        event.message_obj.message_id = f"cmd-{self.command_index}"
        return "\n".join([value async for value in self.plugin.manage_command(event)])

    def message(self, member, group, message_id, union="", role="member"):
        event = suite.FakeEvent(self.client, "消息内容")
        event.get_group_id = lambda: group
        event.get_sender_id = lambda: member
        event.is_at_or_wake_command = False
        event.message_obj.message_id = message_id
        event.message_obj.raw_message = {
            "id": message_id,
            "group_openid": group,
            "author": {
                "member_openid": member,
                "union_openid": union,
                "member_role": role,
                "member_nickname": "同名",
            },
        }
        return event

    async def test_command_block_restart_cross_group_message_and_release(self):
        self.plugin.config["auto_review_groups"].append(
            {
                "group_openid": "other",
                "platform_id": "platform-1",
                "member_whitelist": "second",
            }
        )
        await self.plugin.audit_group_message(
            self.message("first", "group-1", "old", "union")
        )
        self.request.return_value = {"remove_members_result": "success"}
        self.assertIn("恰好提及", await self.command("/全局拉黑"))
        self.assertIn("自己", await self.command("/踢人 admin-1"))
        self.assertIn("已保存", await self.command("/黑名单设置 开 开 2"))
        self.request.assert_not_awaited()
        result = await self.command("/全局拉黑@同名", [{"member_openid": "first"}])
        self.assertIn("已踢出 1 人", result)
        self.assertIn("first", await self.command("/全局黑名单"))
        self.assertEqual(self.request.await_count, 2)
        self.plugin.management = suite.module.GroupManagement(self.plugin)
        await self.plugin._load_state()
        self.request.reset_mock()
        self.plugin._moderation.record_message("other", "second", "earlier", "member")
        self.plugin._moderation.record_message("other", "innocent", "ignore", "member")
        self.plugin._moderation.record_message("other", "second", "previous", "member")
        for event in (
            self.message("first", "other", "conflicting", "different"),
            self.message("innocent", "other", "same-name"),
            self.message("third", "other", "admin", "union", "admin"),
            self.message("second", "unbound", "different-group", "union"),
        ):
            await self.plugin.audit_group_message(event)
        self.request.assert_not_awaited()
        event = self.message("second", "other", "current", "union")
        await self.plugin.audit_group_message(event)
        await self.plugin.audit_group_message(event)
        self.assertTrue(event.stopped)
        self.assertEqual(
            self.request.await_args_list,
            [
                call(
                    "POST",
                    "/v2/groups/other/batch_remove_members",
                    body={"member_openids": ["second"]},
                ),
                call("DELETE", "/v2/groups/other/messages/current"),
                call("DELETE", "/v2/groups/other/messages/previous"),
            ],
        )
        self.assertIn("已踢出", self.plugin._violation_records[-1]["reason"])
        self.assertIn("共 0 人", await self.command("/全局解黑 first"))
        await self.plugin.audit_group_message(
            self.message("second", "other", "after", "union")
        )
        self.assertEqual(self.request.await_count, 3)

    async def test_blacklist_precedes_ai_filter_and_recall_can_be_disabled(self):
        self.plugin.config.update(
            global_ai_input_block_enabled=True, global_ai_input_block_keywords="内容"
        )
        self.request.return_value = {"remove_members_result": "success"}
        await self.command("/黑名单设置 关 关 3")
        await self.command("/全局拉黑 first")
        await self.command("/黑名单设置 开 关 3")
        self.request.assert_awaited_once_with(
            "POST",
            "/v2/groups/group-1/batch_remove_members",
            body={"member_openids": ["first"]},
        )
        self.request.reset_mock()
        event = self.message("first", "group-1", "blocked", "union")
        await self.plugin.block_ai_input(event)
        self.assertTrue(event.stopped)
        self.request.assert_awaited_once_with(
            "POST",
            "/v2/groups/group-1/batch_remove_members",
            body={"member_openids": ["first"]},
        )
        self.assertIn("已关闭撤回", self.plugin._violation_records[-1]["reason"])
        self.assertEqual(self.client.api.messages, [])
        self.assertEqual(
            self.plugin.management.match("other", "second", "union"), "first"
        )

    async def test_only_verified_binding_not_claimed_uid_links_groups(self):
        self.request.return_value = {"remove_members_result": "success"}
        await self.command("/黑名单设置 关 关 1")
        await self.command("/全局拉黑 first")
        self.plugin._uid_bindings["123"] = {
            "members": {"group-1": "first", "other": "second"}
        }
        self.plugin._rebuild_uid_binding_index()
        self.assertEqual(self.plugin.management.match("other", "second"), "first")
        self.assertFalse(self.plugin.management.match("other", "123"))
        self.plugin._uid_bindings.clear()
        self.assertFalse(self.plugin.management.match("other", "second"))

    async def test_strategy_later_page_and_loop_guard(self):
        page = {"strategies": [], "next_cursor": "cursor"}
        strategy = {"group_openids": ["group-1"], "strategy_id": "st"}
        api = suite.module.QQGroupAPI(self.client)
        self.request.side_effect = [page, {"strategies": [strategy]}, page, page]
        self.assertEqual(await self.plugin._find_strategy(api, "group-1"), strategy)
        with self.assertRaisesRegex(RuntimeError, "分页"):
            await self.plugin._find_strategy(api, "group-1")

    async def test_mentions_supply_identity_without_prior_message(self):
        self.request.return_value = {"remove_members_result": "success"}
        await self.command("/黑名单设置 关 关 2")
        mention = {
            "member_openid": "a",
            "union_openid": "UNION",
            "member_nickname": "甲",
        }
        await self.command("/全局拉黑 @甲", [mention])
        management = self.plugin.management
        self.assertEqual(management.match("other", "b", "union"), "a")
        self.assertEqual(management.records["a"]["username"], "甲")
        protected = dict(mention, member_openid="c", member_role="owner")
        self.assertIn("群主", await self.command("/踢出 @群主", [protected]))
        self.request.assert_awaited_once_with(
            "POST",
            "/v2/groups/group-1/batch_remove_members",
            body={"member_openids": ["a"]},
        )

    async def test_bound_alias_update_keeps_source_through_reload(self):
        self.request.return_value = {"remove_members_result": "success"}
        await self.command("/黑名单设置 关 关 1")
        await self.command("/全局拉黑 first")
        self.plugin.config["auto_review_groups"].append(
            {"group_openid": "other", "platform_id": "platform-1"}
        )
        self.plugin._uid_bindings["123"] = {
            "members": {"group-1": "first", "other": "second"},
            "union_openid": "u",
        }
        self.plugin._rebuild_uid_binding_index()
        await self.manage(
            "global_add",
            group_openid="other",
            member_openids=["second"],
            confirmed=True,
        )
        restored = suite.module.GroupManagement(self.plugin)
        restored.load(self.plugin._kv[suite.module.BLOCKLIST_KEY])
        self.assertEqual(restored.match("third", "new", "u"), "first")
        self.assertEqual(restored.records["first"]["group_openid"], "group-1")
        await self.manage(
            "global_del",
            group_openid="other",
            member_openids=["second"],
            confirmed=True,
        )
        self.assertFalse(self.plugin.management.records)
        self.assertEqual(
            self.request.await_args_list,
            [
                call(
                    "POST",
                    f"/v2/groups/{group}/batch_remove_members",
                    body={"member_openids": [member]},
                )
                for group, member in (("group-1", "first"), ("other", "second"))
            ],
        )

    async def test_repeated_identity_and_invalid_legacy_data(self):
        self.request.return_value = {"remove_members_result": "success"}
        management = self.plugin.management
        management.load({"records": {"bad": {"member_openid": "bad"}, "invalid": None}})
        self.assertFalse(management.records)
        await self.command("/黑名单设置 关 关 1")
        for member in ("a", "b"):
            management.observe("group-1", member, {"union_openid": "u"})
        await self.manage("global_add", member_openids=["a", "b"], confirmed=True)
        self.assertEqual(len(management.records), 1)
        await self.manage("global_del", member_openids=["b"], confirmed=True)
        self.assertFalse(management.records)
        self.request.assert_awaited_once_with(
            "POST",
            "/v2/groups/group-1/batch_remove_members",
            body={"member_openids": ["a", "b"]},
        )
