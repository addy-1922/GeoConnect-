"""Tests for Redis-backed connection-aware presence and location privacy."""

import asyncio
from unittest.mock import AsyncMock, Mock, patch

from django.test import SimpleTestCase

from locations import presence
from locations.consumers import LocationConsumer


class PresenceTrackingTests(SimpleTestCase):
    @patch("locations.presence._get_client")
    def test_mark_online_tracks_room_and_user_socket_counts(self, get_client):
        client = Mock()
        client.eval.return_value = [2, 3]
        get_client.return_value = client

        result = presence.mark_online(12, 34, "specific-channel")

        self.assertEqual(result, (2, 3))
        args = client.eval.call_args.args
        self.assertEqual(args[1], 3)
        self.assertEqual(args[2:5], (
            "presence:room:12:user:34:connections",
            "presence:room:12",
            "presence:user:34:connections",
        ))
        self.assertEqual(args[5], "specific-channel")

    @patch("locations.presence._get_client")
    def test_mark_offline_returns_remaining_connection_counts(self, get_client):
        client = Mock()
        client.eval.return_value = [1, 2]
        get_client.return_value = client

        result = presence.mark_offline(12, 34, "specific-channel")

        self.assertEqual(result, (1, 2))

    @patch("locations.presence._get_client", side_effect=RuntimeError("Redis down"))
    def test_redis_failure_does_not_claim_user_is_offline(self, _get_client):
        self.assertEqual(presence.mark_offline(12, 34, "channel"), (None, None))


class LocationDeliveryPrivacyTests(SimpleTestCase):
    def test_queued_location_update_is_not_sent_after_sharing_stops(self):
        async def scenario():
            consumer = LocationConsumer()
            consumer._is_sharing = AsyncMock(return_value=False)
            consumer._send_if_member = AsyncMock()

            await consumer.location_update({
                "user": {"user_id": 34},
                "latitude": 51.5,
                "longitude": -0.09,
            })

            consumer._send_if_member.assert_not_awaited()

        asyncio.run(scenario())

    def test_location_shared_event_is_not_sent_if_flag_is_off(self):
        async def scenario():
            consumer = LocationConsumer()
            consumer._is_sharing = AsyncMock(return_value=False)
            consumer._send_if_member = AsyncMock()

            await consumer.location_shared({"user": {"user_id": 34}})

            consumer._send_if_member.assert_not_awaited()

        asyncio.run(scenario())

    def test_location_update_is_sent_while_sharing_is_enabled(self):
        async def scenario():
            consumer = LocationConsumer()
            consumer._is_sharing = AsyncMock(return_value=True)
            consumer._send_if_member = AsyncMock()
            event = {
                "user": {"user_id": 34},
                "latitude": 51.5,
                "longitude": -0.09,
            }

            await consumer.location_update(event)

            consumer._send_if_member.assert_awaited_once_with({
                "type": "location_update",
                **event,
            })

        asyncio.run(scenario())
