# -*- coding: utf-8 -*-
import unittest
from unittest.mock import patch, AsyncMock, mock_open
import time

from system import alarm_state
from system.background import temperature_monitor_loop

class AsyncIOThrottleTestException(Exception):
    pass

class TestNetworkSpeedMonitor(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        alarm_state.last_net_speed_check_monotonic = 0.0
        alarm_state.last_disk_check_monotonic = time.monotonic() + 999999
        alarm_state.network_speed_low_active = False
        alarm_state.alarm_chat_id = 123456

    @patch("system.background.asyncio.sleep", side_effect=AsyncIOThrottleTestException())
    @patch("system.background.add_notification")
    @patch("aiogram.Bot")
    async def test_network_speed_drop(self, mock_bot_cls, mock_add_notif, mock_sleep):
        mock_bot = mock_bot_cls.return_value
        mock_bot.send_message = AsyncMock()

        m = mock_open(read_data="100\n")
        with patch("builtins.open", m):
            try:
                await temperature_monitor_loop(mock_bot)
            except AsyncIOThrottleTestException:
                pass

        self.assertTrue(alarm_state.network_speed_low_active)
        mock_bot.send_message.assert_awaited_once()
        sent_msg = mock_bot.send_message.call_args[0][1]
        self.assertIn("ПРОСІДАННЯ МЕРЕЖІ", sent_msg)
        self.assertIn("100 Мбіт/с", sent_msg)
        self.assertIn("enp2s0f1", sent_msg)
        mock_add_notif.assert_called_once()

    @patch("system.background.asyncio.sleep", side_effect=AsyncIOThrottleTestException())
    @patch("system.background.add_notification")
    @patch("aiogram.Bot")
    async def test_network_speed_restore(self, mock_bot_cls, mock_add_notif, mock_sleep):
        alarm_state.network_speed_low_active = True
        mock_bot = mock_bot_cls.return_value
        mock_bot.send_message = AsyncMock()

        m = mock_open(read_data="1000\n")
        with patch("builtins.open", m):
            try:
                await temperature_monitor_loop(mock_bot)
            except AsyncIOThrottleTestException:
                pass

        self.assertFalse(alarm_state.network_speed_low_active)
        mock_bot.send_message.assert_awaited_once()
        sent_msg = mock_bot.send_message.call_args[0][1]
        self.assertIn("МЕРЕЖА ВІДНОВЛЕНА", sent_msg)
        self.assertIn("1000 Мбіт/с", sent_msg)
        self.assertIn("enp2s0f1", sent_msg)
        mock_add_notif.assert_called_once()
