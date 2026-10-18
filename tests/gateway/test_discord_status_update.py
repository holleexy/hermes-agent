"""Tests for DiscordAdapter.send_or_update_status."""

from __future__ import annotations

import asyncio
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from gateway.config import PlatformConfig
from gateway.platforms.base import SendResult


def _ensure_discord_mock():
    if "discord" in sys.modules and hasattr(sys.modules["discord"], "__file__"):
        return

    discord_mod = MagicMock()
    discord_mod.Intents.default.return_value = MagicMock()
    discord_mod.Client = MagicMock
    discord_mod.File = MagicMock
    discord_mod.DMChannel = type("DMChannel", (), {})
    discord_mod.Thread = type("Thread", (), {})
    discord_mod.ForumChannel = type("ForumChannel", (), {})
    discord_mod.ui = SimpleNamespace(
        View=object,
        button=lambda *a, **k: (lambda fn: fn),
        Button=object,
    )
    discord_mod.ButtonStyle = SimpleNamespace(
        success=1,
        primary=2,
        secondary=2,
        danger=3,
        green=1,
        grey=2,
        blurple=2,
        red=3,
    )
    discord_mod.Color = SimpleNamespace(
        orange=lambda: 1,
        green=lambda: 2,
        blue=lambda: 3,
        red=lambda: 4,
        purple=lambda: 5,
    )
    discord_mod.Interaction = object
    discord_mod.Embed = MagicMock
    discord_mod.app_commands = SimpleNamespace(
        describe=lambda **kwargs: (lambda fn: fn),
        choices=lambda **kwargs: (lambda fn: fn),
        Choice=lambda **kwargs: SimpleNamespace(**kwargs),
    )

    ext_mod = MagicMock()
    commands_mod = MagicMock()
    commands_mod.Bot = MagicMock
    ext_mod.commands = commands_mod

    sys.modules.setdefault("discord", discord_mod)
    sys.modules.setdefault("discord.ext", ext_mod)
    sys.modules.setdefault("discord.ext.commands", commands_mod)


_ensure_discord_mock()

from plugins.platforms.discord.adapter import DiscordAdapter  # noqa: E402


@pytest.fixture
def adapter(monkeypatch, tmp_path):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    a = DiscordAdapter(PlatformConfig(enabled=True, token="***"))
    a.send = AsyncMock()
    a.edit_message = AsyncMock()
    return a


@pytest.mark.asyncio
async def test_first_call_sends_and_caches_message_id(adapter):
    adapter.send.return_value = SendResult(success=True, message_id="100")

    result = await adapter.send_or_update_status("chat-1", "lifecycle", "starting")

    assert result.success is True
    assert result.message_id == "100"
    adapter.send.assert_awaited_once_with("chat-1", "starting", metadata=None)
    adapter.edit_message.assert_not_awaited()
    assert adapter._status_message_ids[("chat-1", "lifecycle", "")] == ("100", None)


@pytest.mark.asyncio
async def test_second_call_with_same_key_edits_cached_message(adapter):
    adapter.send.return_value = SendResult(success=True, message_id="100")
    adapter.edit_message.return_value = SendResult(success=True, message_id="100")

    await adapter.send_or_update_status("chat-1", "lifecycle", "starting")
    result = await adapter.send_or_update_status("chat-1", "lifecycle", "ready")

    assert result.success is True
    adapter.send.assert_awaited_once_with("chat-1", "starting", metadata=None)
    adapter.edit_message.assert_awaited_once_with(
        "chat-1", "100", "ready", finalize=True, metadata={}
    )


@pytest.mark.asyncio
async def test_distinct_status_keys_are_independent(adapter):
    adapter.send.side_effect = [
        SendResult(success=True, message_id="100"),
        SendResult(success=True, message_id="200"),
    ]

    await adapter.send_or_update_status("chat-1", "lifecycle", "starting")
    await adapter.send_or_update_status("chat-1", "model-switch", "switched")

    assert adapter.send.await_count == 2
    adapter.edit_message.assert_not_awaited()
    assert adapter._status_message_ids == {
        ("chat-1", "lifecycle", ""): ("100", None),
        ("chat-1", "model-switch", ""): ("200", None),
    }


@pytest.mark.asyncio
async def test_edit_failure_drops_cache_and_sends_fresh(adapter):
    adapter.send.side_effect = [
        SendResult(success=True, message_id="100"),
        SendResult(success=True, message_id="200"),
    ]
    adapter.edit_message.return_value = SendResult(
        success=False, error="Unknown Message"
    )

    await adapter.send_or_update_status("chat-1", "lifecycle", "starting")
    result = await adapter.send_or_update_status("chat-1", "lifecycle", "restarted")

    assert result.success is True
    assert result.message_id == "200"
    assert adapter.send.await_count == 2
    adapter.edit_message.assert_awaited_once_with(
        "chat-1", "100", "restarted", finalize=True, metadata={}
    )
    assert adapter._status_message_ids[("chat-1", "lifecycle", "")] == ("200", None)


@pytest.mark.asyncio
async def test_distinct_thread_ids_are_independent(adapter):
    adapter.send.side_effect = [
        SendResult(success=True, message_id="100"),
        SendResult(success=True, message_id="200"),
    ]
    adapter.edit_message.return_value = SendResult(success=True, message_id="100")

    await adapter.send_or_update_status(
        "chat-1", "lifecycle", "starting", metadata={"thread_id": "456"}
    )
    await adapter.send_or_update_status(
        "chat-1", "lifecycle", "switched", metadata={"thread_id": "789"}
    )
    await adapter.send_or_update_status(
        "chat-1", "lifecycle", "ready", metadata={"thread_id": "456"}
    )

    assert adapter.send.await_count == 2
    adapter.edit_message.assert_awaited_once_with(
        "chat-1", "100", "ready", finalize=True, metadata={"thread_id": "456"}
    )
    assert adapter._status_message_ids == {
        ("chat-1", "lifecycle", "456"): ("100", "456"),
        ("chat-1", "lifecycle", "789"): ("200", "789"),
    }


@pytest.mark.asyncio
async def test_forum_thread_id_is_retained_for_parent_channel_edit(adapter):
    adapter.send.return_value = SendResult(
        success=True,
        message_id="100",
        raw_response={"thread_id": "789"},
    )
    adapter.edit_message.return_value = SendResult(success=True, message_id="100")

    await adapter.send_or_update_status("chat-1", "lifecycle", "starting")
    result = await adapter.send_or_update_status("chat-1", "lifecycle", "ready")

    assert result.success is True
    assert adapter.send.await_count == 1
    adapter.edit_message.assert_awaited_once_with(
        "chat-1", "100", "ready", finalize=True, metadata={"thread_id": "789"}
    )
    assert adapter._status_message_ids[("chat-1", "lifecycle", "")] == ("100", "789")


@pytest.mark.asyncio
async def test_forum_edit_failure_falls_back_and_retains_new_thread_id(adapter):
    adapter.send.side_effect = [
        SendResult(
            success=True,
            message_id="100",
            raw_response={"thread_id": "789"},
        ),
        SendResult(
            success=True,
            message_id="200",
            raw_response={"thread_id": "901"},
        ),
    ]
    adapter.edit_message.return_value = SendResult(
        success=False, error="Unknown Message"
    )

    await adapter.send_or_update_status("chat-1", "lifecycle", "starting")
    result = await adapter.send_or_update_status("chat-1", "lifecycle", "restarted")

    assert result.success is True
    assert result.message_id == "200"
    assert adapter.send.await_count == 2
    adapter.edit_message.assert_awaited_once_with(
        "chat-1", "100", "restarted", finalize=True, metadata={"thread_id": "789"}
    )
    assert adapter._status_message_ids[("chat-1", "lifecycle", "")] == ("200", "901")


@pytest.mark.asyncio
async def test_edit_message_uses_thread_channel_from_metadata(adapter):
    parent_message = SimpleNamespace(edit=AsyncMock())
    thread_message = SimpleNamespace(edit=AsyncMock())
    parent_channel = SimpleNamespace(
        get_partial_message=MagicMock(return_value=parent_message),
    )
    thread_channel = SimpleNamespace(
        get_partial_message=MagicMock(return_value=thread_message),
    )
    get_channel = MagicMock(
        side_effect=lambda channel_id: {
            123: parent_channel,
            456: thread_channel,
        }.get(channel_id),
    )
    adapter._client = SimpleNamespace(
        get_channel=get_channel,
        fetch_channel=AsyncMock(),
    )

    result = await DiscordAdapter.edit_message(
        adapter,
        "123",
        "100",
        "ready",
        metadata={"thread_id": "456"},
    )

    assert result.success is True
    get_channel.assert_called_once_with(456)
    thread_channel.get_partial_message.assert_called_once_with(100)
    thread_message.edit.assert_awaited_once_with(content="ready")
    parent_channel.get_partial_message.assert_not_called()
    parent_message.edit.assert_not_awaited()


@pytest.mark.asyncio
async def test_edit_message_fetches_uncached_thread_channel_from_metadata(adapter):
    thread_message = SimpleNamespace(edit=AsyncMock())
    thread_channel = SimpleNamespace(
        get_partial_message=MagicMock(return_value=thread_message),
    )
    get_channel = MagicMock(return_value=None)
    fetch_channel = AsyncMock(return_value=thread_channel)
    adapter._client = SimpleNamespace(
        get_channel=get_channel,
        fetch_channel=fetch_channel,
    )

    result = await DiscordAdapter.edit_message(
        adapter,
        "123",
        "100",
        "ready",
        metadata={"thread_id": "456"},
    )

    assert result.success is True
    get_channel.assert_called_once_with(456)
    fetch_channel.assert_awaited_once_with(456)
    thread_channel.get_partial_message.assert_called_once_with(100)
    thread_message.edit.assert_awaited_once_with(content="ready")


@pytest.mark.asyncio
async def test_edit_message_unknown_message_10008_returns_failure(adapter):
    message = SimpleNamespace(
        edit=AsyncMock(
            side_effect=RuntimeError(
                "400 Bad Request (error code: 10008): Unknown Message"
            )
        )
    )
    channel = SimpleNamespace(get_partial_message=MagicMock(return_value=message))
    adapter._client = SimpleNamespace(
        get_channel=MagicMock(return_value=channel),
        fetch_channel=AsyncMock(),
    )

    result = await DiscordAdapter.edit_message(adapter, "123", "100", "ready")

    assert result.success is False
    assert "10008" in (result.error or "")


@pytest.mark.asyncio
async def test_concurrent_same_key_serializes_send_and_edit(adapter):
    send_started = asyncio.Event()
    release_send = asyncio.Event()
    second_task_started = asyncio.Event()
    second_task_contending = asyncio.Event()

    async def gated_send(*args, **kwargs):
        send_started.set()
        await release_send.wait()
        return SendResult(success=True, message_id="100")

    adapter.send.side_effect = gated_send
    adapter.edit_message.return_value = SendResult(success=True, message_id="100")

    first = asyncio.create_task(
        adapter.send_or_update_status("chat-1", "lifecycle", "starting")
    )
    await asyncio.wait_for(send_started.wait(), timeout=1)

    key = ("chat-1", "lifecycle", "")
    lock = adapter._status_locks[key]

    async def tracked_acquire():
        if lock.locked():
            second_task_contending.set()
        return await lock.acquire()

    adapter._status_locks[key] = SimpleNamespace(
        acquire=tracked_acquire,
        release=lock.release,
    )

    async def start_second_call():
        second_task_started.set()
        return await adapter.send_or_update_status("chat-1", "lifecycle", "ready")

    second = asyncio.create_task(start_second_call())
    await asyncio.wait_for(second_task_started.wait(), timeout=1)
    await asyncio.wait_for(second_task_contending.wait(), timeout=1)
    assert not second.done()
    release_send.set()

    first_result, second_result = await asyncio.gather(first, second)

    assert first_result.success is True
    assert second_result.success is True
    adapter.send.assert_awaited_once_with("chat-1", "starting", metadata=None)
    adapter.edit_message.assert_awaited_once_with(
        "chat-1", "100", "ready", finalize=True, metadata={}
    )
    assert adapter._status_locks.keys() == adapter._status_lock_users.keys()
    assert adapter._status_locks == {}
    assert adapter._status_lock_users == {}


@pytest.mark.asyncio
async def test_cancelled_same_key_waiter_preserves_status_lock_bookkeeping(adapter):
    send_started = asyncio.Event()
    release_send = asyncio.Event()
    second_task_started = asyncio.Event()
    second_task_contending = asyncio.Event()

    async def gated_send(*args, **kwargs):
        send_started.set()
        await release_send.wait()
        return SendResult(success=True, message_id="100")

    adapter.send.side_effect = gated_send
    adapter.edit_message.return_value = SendResult(success=True, message_id="100")

    first = asyncio.create_task(
        adapter.send_or_update_status("chat-1", "lifecycle", "starting")
    )
    await asyncio.wait_for(send_started.wait(), timeout=1)

    key = ("chat-1", "lifecycle", "")
    lock = adapter._status_locks[key]

    async def tracked_acquire():
        if lock.locked():
            second_task_contending.set()
        return await lock.acquire()

    adapter._status_locks[key] = SimpleNamespace(
        acquire=tracked_acquire,
        release=lock.release,
    )

    async def start_second_call():
        second_task_started.set()
        return await adapter.send_or_update_status("chat-1", "lifecycle", "ready")

    second = asyncio.create_task(start_second_call())
    await asyncio.wait_for(second_task_started.wait(), timeout=1)
    await asyncio.wait_for(second_task_contending.wait(), timeout=1)
    assert not second.done()

    second.cancel()
    with pytest.raises(asyncio.CancelledError):
        await second

    release_send.set()
    first_result = await asyncio.wait_for(first, timeout=1)

    assert first_result.success is True
    assert adapter._status_locks.keys() == adapter._status_lock_users.keys()
    assert adapter._status_locks == {}
    assert adapter._status_lock_users == {}

    fresh_result = await adapter.send_or_update_status(
        "chat-1", "lifecycle", "fresh"
    )

    assert fresh_result.success is True
    adapter.edit_message.assert_awaited_once_with(
        "chat-1", "100", "fresh", finalize=True, metadata={}
    )
    assert adapter._status_locks.keys() == adapter._status_lock_users.keys()
    assert adapter._status_locks == {}
    assert adapter._status_lock_users == {}
