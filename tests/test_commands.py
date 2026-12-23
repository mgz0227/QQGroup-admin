import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call, patch

if __package__:
    from . import test_main as suite
else:
    import test_main as suite


class GroupCommandsTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.plugin, self.client = suite.PluginFlowTest().plugin()
        self.plugin.context.register_web_api = Mock()
        self.plugin._web.register_routes()
        routes = {
            (methods[0], path.removeprefix("/astrbot_plugin_qqgroup_admin/")): route
            for path, route, methods, _ in (
                item.args
                for item in self.plugin.context.register_web_api.call_args_list
            )
        }
        self.get = routes["GET", "commands"]
        self.save = routes["POST", "commands/save"]
        self.plugin._web._payload = AsyncMock()
        self.request = self.enterContext(
            patch.object(suite.module.QQGroupAPI, "_request", new_callable=AsyncMock)
        )
        self.request.return_value = {"remove_members_result": "success"}

    def event(self, text, role="admin", *, mid="cmd", mentions=None):
        event = suite.FakeEvent(self.client, text)
        event.is_at_or_wake_command = text.startswith("/")
        event.should_call_llm = Mock()
        event.message_obj.message_id = mid
        event.message_obj.raw_message.author.member_role = role
        event.message_obj.raw_message.mentions = mentions or []
        return event

    async def run_command(self, event):
        return [result async for result in self.plugin.manage_command(event)]

    def native_matches(self, event):
        with patch.dict(
            suite.module.star_map,
            {suite.module.__name__: SimpleNamespace(star_cls=self.plugin)},
        ):
            return [
                key
                for key, native in self.plugin.native_commands.items()
                if native.filter(event, self.plugin.config)
            ]

    def test_native_commands_have_unique_handlers_and_resolve_once(self):
        commands = self.plugin.native_commands
        self.assertEqual(commands.keys(), suite.module.COMMANDS.keys())
        self.assertEqual(len(commands), 33)
        names = set()
        for key, native in commands.items():
            handler = native.handler_md.handler
            names.add(handler.__name__)
            self.assertIs(getattr(type(self.plugin), handler.__name__), handler)
            self.assertIsInstance(native, suite.TestCommandFilter)
            self.assertIn(native, native.handler_md.event_filters)
            self.assertIn(native.command_name, handler.__doc__)
            for prefix in ("", "/"):
                event = self.event(prefix + native.command_name)
                event.get_message_str = Mock(return_value=event.message_str)
                self.assertEqual(self.native_matches(event), [key])
                event.get_message_str.assert_called_once()
        self.assertEqual(len(names), len(commands))
        self.assertEqual(self.native_matches(self.event("踢足球")), [])
        guild = self.event("群帮助")
        guild.message_obj.raw_message.group_openid = ""
        self.assertEqual(self.native_matches(guild), [])

    async def test_native_switch_applies_to_all_spellings_including_web_alias(self):
        await self.configure({"kick": {"name": "踢"}})
        native = self.plugin.native_commands["kick"]
        for text in ("踢人 @甲", "踢出@甲", "/踢 @甲", "踢@甲"):
            self.assertEqual(self.native_matches(self.event(text)), ["kick"])
        event = self.event("踢@甲", mentions=[{"member_openid": "u"}])
        [key] = self.native_matches(event)
        handler = self.plugin.native_commands[key].handler_md.handler
        with patch.object(native.handler_md, "enabled", False):
            for text in ("踢人 @甲", "踢出@甲", "/踢 @甲", "踢@甲"):
                self.assertEqual(self.native_matches(self.event(text)), [])
            self.assertEqual([r async for r in handler(self.plugin, event)], [])
            [help_text] = await self.run_command(self.event("群帮助", mid="help"))
            self.assertNotIn("/踢 @成员", help_text)
        self.request.assert_not_awaited()
        [reply] = [r async for r in handler(self.plugin, event)]
        self.assertIn("已踢出 1 人", reply)
        self.request.assert_awaited_once()

    async def test_native_rename_and_conflicting_alias_never_route_to_wrong_action(
        self,
    ):
        await self.configure({"kick": {"name": "踢"}})
        native = self.plugin.native_commands["help"]
        with (
            patch.object(native, "command_name", "群管 帮助"),
            patch.object(native, "alias", {"Help!", "踢", "菜单"}),
        ):
            for text in ("群管 帮助", "/help!", "菜单"):
                self.assertEqual(self.native_matches(self.event(text)), ["help"])
            for text in ("群帮助", "踢 @甲"):
                self.assertEqual(self.native_matches(self.event(text)), [])
            self.assertEqual(self.native_matches(self.event("踢出 @甲")), ["kick"])
            data = (await self.get())["data"]
            data["commands"][0]["name"] = "菜单"
            self.plugin._web._payload.return_value = data
            self.assertEqual((await self.save())[1], 400)
        self.request.assert_not_awaited()

    async def test_astrbot_permission_denial_stops_other_replies(self):
        event = self.event("/踢出 @甲", "member")
        self.assertEqual(self.native_matches(event), ["kick"])
        event.get_extra = Mock(return_value=[])
        self.plugin._audit_group_message_impl = AsyncMock()
        await self.plugin.block_ai_input(event)
        self.assertTrue(event.stopped)
        event.should_call_llm.assert_called_once_with(True)
        self.plugin._audit_group_message_impl.assert_awaited_once_with(
            event, blacklist_only=True, silent=True
        )
        self.request.assert_not_awaited()

    async def configure(self, changes):
        data = (await self.get())["data"]
        rows = {row["key"]: row for row in data["commands"]}
        for key, values in changes.items():
            rows[key].update(values)
        self.plugin._web._payload.return_value = data
        result = await self.save()
        self.assertEqual(result["data"], data)
        return data

    async def test_names_work_without_prefix_support_at_and_survive_reload(self):
        saved = await self.configure({"kick": {"name": "踢"}})
        self.plugin.commands = suite.module.CommandPreferences(self.plugin)
        await self.plugin._load_state()
        self.assertEqual((await self.get())["data"], saved)
        for text in (
            "踢 @甲",
            "/踢@甲",
            "踢<@!qq>",
            '踢<qqbot-at-user id="qq" />',
            "踢出 @甲",
            "/踢人 @甲 确认",
        ):
            with self.subTest(text=text):
                event = self.event(
                    text, "owner", mid=text, mentions=[{"member_openid": "u"}]
                )
                [out] = await self.run_command(event)
                self.assertIn("已踢出 1 人", out)
                self.request.assert_awaited_once_with(
                    "POST",
                    "/v2/groups/group-1/batch_remove_members",
                    body={"member_openids": ["u"]},
                )
                self.request.reset_mock()
                self.assertTrue(event.stopped)
                event.should_call_llm.assert_called_once_with(True)
        [help_text] = await self.run_command(self.event("群帮助"))
        self.assertIn("/踢 @成员", help_text)
        self.assertNotIn("确认", help_text)

    async def test_non_admin_never_executes_or_replies_including_framework_admin(self):
        await self.configure({"kick": {"name": "踢", "recall_enabled": True}})
        self.plugin._schedule_recall = Mock()
        self.plugin.management.run = AsyncMock()
        for role in ("member", None, "", "unexpected"):
            for text in (
                "踢 @甲",
                "/踢出",
                "禁言@甲 10",
                "审核设置",
                "/全局拉黑 x",
                "群帮助",
            ):
                event = self.event(text, role)
                event.role = "admin"
                event.is_admin = lambda: True
                self.assertEqual(await self.run_command(event), [])
                self.assertTrue(event.stopped)
                event.should_call_llm.assert_called_once_with(True)
        self.plugin._schedule_recall.assert_not_called()
        self.plugin.management.run.assert_not_awaited()
        self.request.assert_not_awaited()
        self.assertEqual(self.client.api.messages, [])
        self.assertEqual(self.plugin._violation_records, [])

    async def test_unrelated_chat_and_guild_messages_are_untouched(self):
        await self.configure({"kick": {"name": "踢"}})
        for text in (
            "我想踢 @甲",
            "踢足球",
            "踢出群",
            "//踢 @甲",
            "踢，明天",
            "其他指令",
        ):
            event = self.event(text)
            self.assertEqual(await self.run_command(event), [])
            self.assertFalse(event.stopped)
            event.should_call_llm.assert_not_called()
        event = self.event("踢 x")
        event.message_obj.raw_message.group_openid = ""
        self.assertEqual(await self.run_command(event), [])
        self.assertFalse(event.stopped)
        self.request.assert_not_awaited()

    async def test_raw_qq_role_duplicate_delivery_and_immediate_global_kick(self):
        await self.configure({"global_add": {"name": "Ban"}})
        event = self.event("ban@小明", "member")
        event.message_obj.raw_message.raw_data = {
            "author": {"member_openid": "admin-1", "member_role": "admin"},
            "mentions": [{"member_openid": "target", "member_role": "member"}],
            "msg_seq": "42",
        }
        [out] = await self.run_command(event)
        self.assertIn("全局黑名单已保存", out)
        self.assertIn("已踢出", out)
        self.assertEqual(await self.run_command(event), [])
        self.request.assert_awaited_once_with(
            "POST",
            "/v2/groups/group-1/batch_remove_members",
            body={"member_openids": ["target"]},
        )

    async def test_blocked_members_cannot_bypass_moderation_using_commands(self):
        await self.run_command(self.event("全局拉黑 target"))
        self.request.reset_mock()
        event = self.event("踢人 x", "member", mid="blocked")
        event.message_obj.raw_message.author.member_openid = "target"
        self.assertEqual(await self.run_command(event), [])
        self.request.assert_awaited_once_with(
            "DELETE", "/v2/groups/group-1/messages/blocked"
        )
        self.assertEqual(self.client.api.messages, [])

    async def test_command_recall_tracks_original_and_actual_reply_separately(self):
        await self.configure(
            {
                "kick": {
                    "recall_enabled": True,
                    "recall_seconds": 7,
                    "reply_recall": "on",
                }
            }
        )
        self.plugin._schedule_recall = Mock()
        self.plugin.config["bot_message_recall_seconds"] = 60
        event = self.event("踢出 x")
        event._post_send_one = AsyncMock(return_value={"id": "receipt"})
        results = self.plugin.manage_command(event)
        self.assertIn("已踢出", await anext(results))
        self.assertFalse(event.stopped)
        await self.plugin.track_core_group_reply_recall(event)
        await event._post_send_one("message-chain")
        with self.assertRaises(StopAsyncIteration):
            await anext(results)
        self.assertTrue(event.stopped)
        self.assertEqual(
            self.plugin._schedule_recall.call_args_list,
            [
                call(self.client, "group-1", "cmd", 7, "command"),
                call(self.client, "group-1", "receipt", 7, "bot-message"),
            ],
        )

    async def test_reply_recall_can_override_or_follow_group_even_if_original_is_kept(
        self,
    ):
        self.plugin.config["bot_message_recall_seconds"] = 70
        self.plugin._schedule_recall = Mock()
        for mode, delay in (("off", 0), ("inherit", 70), ("on", 12)):
            await self.configure({"help": {"reply_recall": mode, "recall_seconds": 12}})
            event = self.event("群帮助", mid=mode)
            event._post_send_one = AsyncMock(return_value=SimpleNamespace(id="receipt"))
            await self.run_command(event)
            await event._post_send_one("sent")
            if delay:
                self.plugin._schedule_recall.assert_called_once_with(
                    self.client, "group-1", "receipt", delay, "bot-message"
                )
            else:
                self.plugin._schedule_recall.assert_not_called()
            self.plugin._schedule_recall.reset_mock()

    async def test_direct_mute_markdown_receipt_uses_command_delay(self):
        await self.configure(
            {"mute": {"name": "禁", "reply_recall": "on", "recall_seconds": 5}}
        )
        self.plugin.config["mute_success_message"] = "{at_user} 已禁言"
        self.plugin._schedule_recall = Mock()
        event = self.event("禁 45", mentions=[{"member_openid": "user"}])
        self.assertEqual(await self.run_command(event), [])
        self.plugin._schedule_recall.assert_called_once_with(
            self.client, "group-1", "sent-1", 5, "bot-message"
        )

    async def test_settings_and_auto_review_writes_need_no_suffix(self):
        [msg] = await self.run_command(self.event("黑名单设置 开 关 2"))
        self.assertIn("已保存", msg)
        self.assertTrue(self.plugin.management.settings["kick_enabled"])
        self.plugin._sync_group_config = AsyncMock(return_value="完成")
        self.plugin._auto_strategy = AsyncMock(
            return_value=(
                self.plugin._api(self.event("")),
                "group-1",
                {"strategy_id": "s1"},
            )
        )
        [msg] = await self.run_command(self.event("自动审核同步", mid="sync"))
        self.assertIn("已同步", msg)
        [msg] = await self.run_command(self.event("自动审核关闭 明天", mid="invalid"))
        self.assertIn("用法", msg)
        self.request.assert_not_awaited()
        [msg] = await self.run_command(self.event("自动审核关闭", mid="close"))
        self.assertIn("已删除", msg)
        self.request.assert_awaited_once()

    async def test_announcement_keeps_final_word_and_skips_reply_override(self):
        await self.configure({"at_all": {"reply_recall": "on"}})
        self.plugin._schedule_recall = Mock()
        await self.run_command(self.event("全体提醒 请在今晚 确认"))
        [sent] = self.client.api.messages
        self.assertEqual(sent["content"], "<qqbot-at-everyone /> 请在今晚 确认")
        self.plugin._schedule_recall.assert_not_called()

    async def test_renamed_panel_entry_uses_current_settings_without_changing_defaults(
        self,
    ):
        await self.configure({"review_settings": {"name": "审查"}})
        api = SimpleNamespace(
            list_group_panels=AsyncMock(return_value={"records": []}),
            create_group_panel=AsyncMock(),
        )
        await self.plugin._sync_command_panel(api)
        [panel] = api.create_group_panel.await_args.args
        self.assertEqual(panel["items"][0]["name"], "/审查")
        self.assertEqual(suite.module.COMMAND_PANEL["items"][0]["name"], "/审核设置")

    async def test_invalid_configuration_never_overwrites_working_settings(self):
        before = await self.configure({"kick": {"name": "Kick"}})
        for invalid in (
            {"name": "kICK"},
            {"name": "踢出"},
            {"name": "踢人"},
            {"name": "/踢"},
            {"name": "1"},
            {"name": "x" * 21},
            {"name": "踢 人"},
            {"name": ".*"},
            {"key": "unknown"},
            {"key": "kick"},
            {"reply_recall": True},
            {"recall_seconds": 0},
            {"recall_seconds": True},
            {"recall_seconds": 111},
            {"recall_enabled": 1},
        ):
            data = (await self.get())["data"]
            data["commands"][1].update(invalid)
            self.plugin._web._payload.return_value = data
            self.assertEqual((await self.save())[1], 400, invalid)
        for data in (None, {}, {"commands": []}):
            self.plugin._web._payload.return_value = data
            self.assertEqual((await self.save())[1], 400)
        self.assertEqual((await self.get())["data"], before)
        self.plugin.put_kv_data = AsyncMock(side_effect=RuntimeError("保存失败"))
        data = (await self.get())["data"]
        data["commands"][0]["name"] = "新名称"
        self.plugin._web._payload.return_value = data
        self.assertEqual((await self.save())[1], 409)
        self.assertEqual((await self.get())["data"], before)
