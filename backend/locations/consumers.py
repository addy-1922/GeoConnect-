"""GeoConnect locations: WebSocket consumer for live location sharing.

Endpoint: /ws/location/<room_id>/

Lifecycle:
    connect        -> authorized member (session auth) joins the room group
    location_update -> upsert last-known location; if sharing was switched on
                       as a side effect, notify the room; then broadcast the
                       fresh coordinate to every socket in the room group
    stop_sharing   -> disable sharing (last-known coordinate stays on disk)
                      and broadcast the stop to the room group

Privacy: a coordinate is broadcast to the room group ONLY while the sender's
sharing flag is on, and only to members connected to THAT room.
"""

from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncJsonWebsocketConsumer

from notifications import services as notification_services
from notifications.models import Notification

from . import services
from .serializers import LocationPacketSerializer


class LocationConsumer(AsyncJsonWebsocketConsumer):
    async def connect(self):
        user = self.scope.get("user")
        if user is None or not user.is_authenticated:
            await self.close(code=4401)
            return

        self.user = user
        self.room_id = int(self.scope["url_route"]["kwargs"]["room_id"])
        # Dedicated group so room-hub frames (presence, chat, markers) never
        # get misrouted to this consumer, and vice-versa.
        self.room_group = f"location_room_{self.room_id}"

        if not await self._is_member(user.id, self.room_id):
            await self.close(code=4403)
            return

        await self.channel_layer.group_add(self.room_group, self.channel_name)
        await self.accept()

    async def disconnect(self, code):
        room_group = getattr(self, "room_group", None)
        if room_group:
            # Last-known location + sharing flag stay persisted; the consumer
            # simply stops relaying updates for this client.
            await self.channel_layer.group_discard(room_group, self.channel_name)

    async def receive_json(self, content, **kwargs):
        # Do not let a removed member keep publishing through an old socket.
        if not await self._ensure_member():
            return

        msg_type = content.get("type")
        if msg_type == "location_update":
            await self._handle_update(content)
        elif msg_type == "stop_sharing":
            await self._handle_stop_sharing()
        else:
            await self.send_json(
                {"type": "error", "message": f"Unknown message type: {msg_type}"}
            )

    async def _handle_update(self, content):
        packet = LocationPacketSerializer(data=content)
        if not packet.is_valid():
            await self.send_json(
                {
                    "type": "error",
                    "message": "; ".join(
                        f"{field}: {', '.join(errors)}"
                        for field, errors in packet.errors.items()
                    ),
                }
            )
            return

        data = packet.validated_data
        location, sharing_just_enabled = await database_sync_to_async(
            services.update_user_location
        )(
            self.user,
            data["latitude"],
            data["longitude"],
            data.get("accuracy"),
        )

        payload = {
            "user": await self._public_user(self.user.id),
            **location.to_dict(),
        }
        # Sharing is a profile-wide setting, so update every room the user
        # belongs to (not only the room where this socket was opened).
        room_ids = await self._user_room_ids(self.user.id)
        for room_id in room_ids:
            group = f"location_room_{room_id}"
            await self.channel_layer.group_send(
                group,
                {"type": "location_update", **payload},
            )

        if sharing_just_enabled:
            await self._notify_rooms(
                room_ids,
                f"{self.user.username} started sharing their location",
                Notification.Type.LOCATION_SHARED,
            )
            for room_id in room_ids:
                await self.channel_layer.group_send(
                    f"location_room_{room_id}",
                    {"type": "location_shared", **payload},
                )

    async def _handle_stop_sharing(self):
        await database_sync_to_async(services.set_location_sharing)(self.user, False)
        room_ids = await self._user_room_ids(self.user.id)
        await self._notify_rooms(
            room_ids,
            f"{self.user.username} stopped sharing their location",
            Notification.Type.LOCATION_STOPPED,
        )
        payload = {"type": "location_stopped", "user": await self._public_user(self.user.id)}
        for room_id in room_ids:
            await self.channel_layer.group_send(f"location_room_{room_id}", payload)

    @staticmethod
    @database_sync_to_async
    def _user_room_ids(user_id):
        from rooms.models import RoomMember

        return list(RoomMember.objects.filter(user_id=user_id).values_list("room_id", flat=True))

    @database_sync_to_async
    def _notify_rooms(self, room_ids, message, type_):
        from rooms.models import Room, RoomMember

        rooms = Room.objects.filter(pk__in=room_ids)
        for room in rooms:
            members = RoomMember.objects.filter(room=room).exclude(user_id=self.user.id)
            for membership in members.select_related("user"):
                notification_services.create_notification(
                    membership.user,
                    message,
                    type_,
                    actor=self.user,
                    room=room,
                )

    # ------------------------------------------------------------------
    # Group event handlers
    # ------------------------------------------------------------------
    async def location_update(self, event):
        # A queued packet may arrive after the sender has stopped sharing.
        # Re-check the sender's current privacy flag before delivering it.
        if await self._is_sharing(event.get("user", {}).get("user_id")):
            await self._send_if_member({"type": "location_update", **event})

    async def location_shared(self, event):
        if await self._is_sharing(event.get("user", {}).get("user_id")):
            await self._send_if_member({"type": "location_shared", **event})

    async def location_stopped(self, event):
        await self._send_if_member({"type": "location_stopped", **event})

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    async def _ensure_member(self):
        if await self._is_member(self.user.id, self.room_id):
            return True
        await self.channel_layer.group_discard(self.room_group, self.channel_name)
        await self.close(code=4403)
        return False

    async def _send_if_member(self, payload):
        if await self._ensure_member():
            await self.send_json(payload)

    @staticmethod
    @database_sync_to_async
    def _is_member(user_id, room_id):
        from rooms.models import RoomMember

        return RoomMember.objects.filter(room_id=room_id, user_id=user_id).exists()

    @staticmethod
    @database_sync_to_async
    def _is_sharing(user_id):
        if not user_id:
            return False
        from accounts.models import Profile

        return Profile.objects.filter(
            user_id=user_id, is_sharing_location=True
        ).exists()

    @staticmethod
    @database_sync_to_async
    def _public_user(user_id):
        from django.contrib.auth import get_user_model

        from accounts.serializers import PublicUserSerializer

        return PublicUserSerializer(get_user_model().objects.get(pk=user_id)).data