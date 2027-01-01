"""Lobby, room and chat handling for an ordinary Tet4 player."""

import asyncio
import json
import logging
import time
from base64 import b64encode
from collections import deque

from . import items, model
from .adaptive import Adaptation
from .attack import CLEARS, CLEAR_LINES, COMBOS, NOTHING, clear_kind, lines_sent
from .engine import HIDDEN, LOOKAHEAD, TON, Bag, Board, Falling, Placement
from .protocol import (SHARED_BAG, Failure, Wire, board_recipient, check, confirmed_piece_seed,
                       directory, json_request, offer_piece_seed, send_json)
from .tbp import Engine
from .watched import field

log = logging.getLogger("tet4bot")
FIELD_PAUSE, UNWATCHED_PAUSE = .065, 2          # as the launcher's (tools/friends.py of the server)
START = "Room_OrderTypeLetsGameStartOkTetris"
END = "Room_OrderTypeLetsGameEndTetrisToC"
OUT = "Room_OrderTypeIWillDieTetris"
SPEED = "Room_OrderTypeSetSpeedLevelTetris"
COUNTDOWN = 3
USAGE = ("create [items]", "join ROOM", "follow NICK", "leave", "team 0/1/2/3",
         "speed PPM", "status", "release", "help")
COMMANDS = frozenset(entry.split()[0] for entry in USAGE)
HELP = "Commands: " + " | ".join(USAGE)
OPTIONS = "N000MNN"
AUTO_START_DELAY = .75
ITEM_MESSAGES = ("Room_OrderTypeItemUseTetris", "Room_OrderTypeItemReflectTetris",
                 "Room_OrderTypeSwitchMatrixTetris")


def supported(options):
    """Items or none, and no map; the third letter is 1 once the room plays in teams."""
    return len(options) >= 5 and options[0] in "NY" and options[1] == "0" and options[4] == "M"


class Bot:
    def __init__(self, host, channel, account, nick, controllers=(), tls=True, seed=None,
                 speed=None, engine=None):
        self.host, self.channel, self.account, self.nickname = host, channel, account, nick
        self.controllers = set(controllers)
        self.controller = None
        self.online_members = set()
        self.public_reply_at = 0
        self.tls = tls
        self.ppm = speed or 120
        self.engine = Engine(engine) if engine else None
        if self.engine:
            log.info("Cold Clear engine: %s", engine)
        else:
            log.info("No Cold Clear engine; using bundled adaptive DQN.")
        seed = int(time.time()) if seed is None else seed
        self.bag = Bag(seed)
        self.round_bag = self.bag
        self.random = self.bag.random
        self.rooms, self.members, self.players, self.watching = {}, {}, set(), set()
        self.teams = {}
        self.round_teams = {}
        self.room_id = self.seat = None
        self.room_options, self.room_host = "", ""
        self.lobby = self.game = self.whisper = None
        self.game_reader = self.play = None
        self.target = self.follow = self.pending = None
        self.leaving = self.round_active = False
        self.leave_retry_at = 0
        self.create_reply = None
        self.cooldown = {}
        self.room_refresh_at = 0
        self.try_after = 0
        self.room_change_at = 0
        self.start_attempt_at = 0
        self.auto_start = True
        self.unwatched = self.shown = 0
        self.held = None
        self.board = self.falling = None
        self.cleared_lines = self.longest_combo = 0
        self.remote_lines = {}
        self.adaptation = Adaptation()
        self.overflow = False
        self.item_round = False
        self.inventory = []
        self.effects = {}
        self.reflecting = []
        self.upcoming = None
        self.preview = deque()
        self.marks = {}
        self.blind = 0
        self.bomb_at = 0

    async def run(self, password, register=False, remember=None):
        tasks = []
        try:
            _, writer, account = await json_request(
                self.host, self.tls, op="register" if register else "login",
                name=self.account, password=password)
            writer.close()
            if remember:
                remember(password)
            arena, channel_id, address, port = await directory(self.host, self.channel)
            self.lobby = await Wire.open(address, port)
            events = self.lobby.events()
            check(await self.lobby.ask(events, "AuthToC", "AuthToS",
                  key=dict(member=self.account, game_id="TET4"), ticket=account["ticket"],
                  method="TicketAuthByMemberId"))
            name = await self.lobby.ask(events, "Channel_GetUserIdToC",
                                        "Channel_GetUserIdByMemberIdToS", member=self.account)
            if name.login_result == 20005:
                check(await self.lobby.ask(events, "Channel_MakeUserIdToC",
                      "Channel_MakeUserIdToS", member=self.nickname))
            else:
                check(name)
                self.nickname = name.member
            self.channel_fields = dict(game_id="TET4", sub_id=arena, channel_id=channel_id)
            check(await self.lobby.ask(events, "Channel_EnterChannelToC",
                  "Channel_EnterChannelByUserIdToS", member=self.nickname, version="7.8",
                  **self.channel_fields))
            self.lobby.say("Channel_GetRoomListToS", **self.channel_fields)
            self.lobby.say("Channel_GetMemberListToS", **self.channel_fields)
            reader, self.whisper, _ = await json_request(
                self.host, self.tls, op="friends", name=self.account, ticket=account["ticket"])
            log.info("%s connected to channel %s", self.nickname, self.channel)
            tasks = [asyncio.create_task(coro) for coro in (
                self.read_lobby(events), self.read_whispers(reader), self.follow_loop(),
                self.show_field())]
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
            raise Failure("The server closed a connection.")
        finally:
            all_tasks = [task for task in (*tasks, self.game_reader, self.play) if task]
            for task in all_tasks:
                task.cancel()
            for wire in (self.game, self.lobby, self.whisper):
                if wire:
                    wire.close()
            await asyncio.gather(*all_tasks, return_exceptions=True)
            if self.engine:
                await self.engine.close()

    def reply(self, source, who, message):
        log.info("%s: %s", who, message)
        if source == "whisper":
            send_json(self.whisper, op="whisper", name=who, text=message)
        elif source == "room" and self.game:
            self.game.say("Chatting_ChatStringToS", role="v4e", k41e=message)
        else:
            self.lobby.say("Chatting_HanChatStringToS", chat=dict(text=dict(message=message)))

    def command(self, source, who, text):
        text = text.split()
        if not text or not who or who == self.nickname:
            return
        first = text[0].lower()
        if first in ("!bot", f"!{self.nickname.lower()}"):
            text = text[1:] or ["help"]
        elif source != "whisper" or first not in COMMANDS:
            return
        command, *args = text
        command = command.lower()
        now = time.monotonic()
        if self.controllers:
            if who not in self.controllers:
                return
        elif who != self.controller:
            if source == "whisper" and who not in self.online_members:
                return
            if (self.controller and command not in ("help", "status")) or command == "release":
                if self.controller and now >= self.public_reply_at:
                    self.public_reply_at = now + 2
                    self.reply(source, who, f"{self.controller} currently controls this bot.")
                return

        if now < self.cooldown.get(who, 0):
            return
        self.cooldown[who] = now + .5
        try:
            result = self.act(command, args, source, who)
        except (Failure, ValueError) as error:
            self.reply(source, who, str(error))
            return
        if not self.controllers and self.controller is None and result and command not in ("help", "status", "release"):
            self.controller = who
            result = f"{who} now controls this bot. {result}"
        if result is None:
            result = HELP if source == "whisper" else f"Prefix commands with !bot. {HELP}"
        self.reply(source, who, result)

    def release_control(self):
        self.controller = None
        self.follow = self.target = self.create_reply = None
        self.public_reply_at = 0

    def act(self, command, args, source, who):
        value = args[0] if len(args) == 1 else ""
        if command in {"join", "follow", "speed"} and not value:
            return None
        if command == "release" and not args and who == self.controller:
            self.release_control()
            return "Control released. Anyone on this channel can control the bot."
        if command == "join":
            if not value.isascii() or not value.isdecimal() or not 1 <= int(value) <= 100:
                raise Failure("Use a room number from 1 to 100.")
            number = int(value)
            self.available(number, waiting=True)
            self.follow, self.target, self.try_after = None, number, 0
            when = " after the current round" if self.round_active else ""
            return f"Heading to room {number}{when}."
        if command == "follow":
            if value.casefold() == self.nickname.casefold():
                raise Failure("Choose another player to follow.")
            online = next((member for member in self.online_members
                           if member.casefold() == value.casefold()), None)
            if online is None:
                folded = value.casefold()
                similar = sorted(member for member in self.online_members
                                 if folded in member.casefold() or member.casefold() in folded)
                hint = f" Did you mean {', '.join(similar[:3])}?" if similar else ""
                raise Failure(f"No player named {value} is online on this channel.{hint}")
            value = online
            self.follow, self.target, self.try_after = value, None, 0
            self.room_refresh_at = 0
            room = self.followed_room()
            if room is None:
                return f"Following {value} on this channel; I will join when they enter an eligible room."
            try:
                self.available(room.room)
            except Failure as error:
                return f"Following {value}, but I cannot enter room {room.room} yet: {error}"
            return f"Following {value} on this channel; I will join room {room.room}."
        if command == "leave" and not args:
            self.follow = None
            if self.game is None:
                self.target = None
                return "Following cleared."
            if not self.round_active:
                self.target = 0
                self.leaving = True
                self.leave_retry_at = time.monotonic() + 1
                self.game.say("Room_ExitRoomToS", member=self.nickname)
                return "Leaving for the lobby."
            self.target = 0
            return "Following cleared; returning to the lobby after the current round."
        if command == "create" and args in ([], ["items"]):
            if self.room_id is not None or self.pending:
                raise Failure("Leave the current room first.")
            self.follow, self.target, self.pending = None, None, "create"
            self.create_reply = source, who
            options = "Y" + OPTIONS[1:] if "items" in args else OPTIONS
            self.lobby.say("Channel_AutoEnterRoomToS", member=self.nickname, room=0xFFFFFFFF,
                           title="Tet4 Bot", options=options, limit=6, k200e="G", **self.channel_fields)
            kind = "Item" if "items" in args else "No Item"
            return f"Creating a public {kind} room; I'll start when players are ready."
        if command == "team":
            if value not in ("0", "1", "2", "3") or not self.game or self.seat is None:
                raise Failure("Join a room and choose team 0, 1, 2 or 3.")
            if self.round_active:
                raise Failure("Wait until the round ends to change team.")
            self.change_team(int(value))
            return f"Team: {value}."
        if command == "speed":
            if not value.isascii() or not value.isdecimal() or not 10 <= int(value) <= 120:
                raise Failure("Set a speed from 10 to 120 pieces/min.")
            self.ppm = int(value)
            return f"Speed limit: {self.ppm} pieces/min."
        if command == "status" and not args:
            where = f"room {self.room_id}" if self.room_id is not None else "lobby"
            following = ""
            if self.follow:
                following = f", following {self.follow}"
                room = self.followed_room()
                if room is None:
                    following += " (waiting for a room)"
                else:
                    try:
                        self.available(room.room)
                    except Failure as error:
                        following += f" (room {room.room}: {error})"
                    else:
                        following += f" (room {room.room})"
            control = self.controller or ("configured players" if self.controllers else "unclaimed")
            return (f"Tet4 Bot: {where}, adaptive up to {self.ppm} pieces/min{following}. "
                    f"Controller: {control}.")
        return None

    def room_players(self):
        return [self.members.get(seat, "") if seat not in self.watching else ""
                for seat in range(6)]

    def start_round(self):
        if not self.game or self.room_host != self.nickname or self.seat is None:
            raise Failure("Only the room host can start.")
        if self.round_active or not supported(self.room_options):
            raise Failure("Wait for an Item or No Item round without a map.")
        players = self.room_players()
        if sum(bool(member) for member in players) < 2:
            raise Failure("The room needs at least two players.")
        teams = {self.teams.get(seat, 0) for seat, name in enumerate(players) if name}
        if teams != {0} and (0 in teams or len(teams) < 2):
            raise Failure("Assign everyone to at least two teams, or select free-for-all.")
        self.game.say("Room_OrderTypeLetsGameStartTetris", seat=self.seat,
                      players=players, teams=[self.teams.get(seat, 0) for seat in range(6)],
                      map="노맵", cells=offer_piece_seed(), _5=1)

    def room_changed(self):
        self.room_change_at = time.monotonic()

    def try_auto_start(self):
        """As host, start as soon as two ready players are in a supported waiting room."""
        now = time.monotonic()
        if (not self.auto_start or not self.game or self.round_active or self.leaving
                or self.pending or self.room_host != self.nickname or self.seat is None
                or not supported(self.room_options)):
            return
        if now < self.room_change_at + AUTO_START_DELAY or now < self.start_attempt_at:
            return
        players = self.room_players()
        if sum(bool(member) for member in players) < 2:
            return
        teams = {self.teams.get(seat, 0) for seat, name in enumerate(players) if name}
        if teams != {0} and (0 in teams or len(teams) < 2):
            return
        self.start_attempt_at = now + 1
        try:
            self.start_round()
        except Failure as error:
            log.info("Could not start automatically: %s", error)

    def available(self, number, waiting=False):
        room = self.rooms.get(number)
        if room is None or not room.state:
            raise Failure("That room is not in the lobby.")
        if not supported(room.options):
            raise Failure("Choose Item or No Item without a map.")
        if room.private or room.options[6:7] == "F":
            raise Failure("Choose a public room without a password.")
        if not waiting and (room.playing or len(room.players) >= room.limit):
            raise Failure("That room is playing or full.")
        return room

    async def follow_loop(self):
        while True:
            if not self.pending and not self.round_active and time.monotonic() >= self.try_after:
                self.navigate()
            self.try_auto_start()
            self.refresh_rooms_if_due()
            await asyncio.sleep(.25)

    def refresh_rooms_if_due(self):
        if not self.follow or not self.lobby or time.monotonic() < self.room_refresh_at:
            return
        self.lobby.say("Channel_GetRoomListToS", **self.channel_fields)
        self.room_refresh_at = time.monotonic() + 2

    def followed_room(self):
        if not self.follow:
            return None
        return next((room for room in self.rooms.values()
                     if any(player.member.casefold() == self.follow.casefold()
                            for player in room.players)), None)

    def navigate(self):
        target = self.target
        if self.follow:
            room = self.followed_room()
            target = room.room if room else None
        if target is None or target == self.room_id:
            return
        if target:
            try:
                self.available(target)
            except Failure:
                return
        if self.game:
            if not self.leaving or time.monotonic() >= self.leave_retry_at:
                self.leaving = True
                self.leave_retry_at = time.monotonic() + 1
                self.game.say("Room_ExitRoomToS", member=self.nickname)
        elif target:
            self.pending = "join"
            self.lobby.say("Channel_GameJoinRoomToS", member=self.nickname, room=target)
        else:
            self.target = None

    async def read_lobby(self, events):
        async for event, body in events:
            if event == "Channel_GetRoomListToC":
                self.rooms = {room.room: room for room in body.rooms if room.state}
            elif event == "Channel_RoomInfoToC":
                if body.info.state:
                    self.rooms[body.info.room] = body.info
                else:
                    self.rooms.pop(body.info.room, None)
            elif event == "Channel_GetMemberListToC":
                self.online_members = {member.member for member in body.members}
            elif event == "Channel_AddMemberToC":
                self.online_members.add(body.member)
            elif event == "Channel_DeleteMemberToC":
                self.online_members.discard(body.member)
                self.cooldown.pop(body.member, None)
                if body.member == self.controller:
                    self.release_control()
            elif event == "Channel_DetectGhostToC":
                self.lobby.say("Channel_DetectGhostToS", value=59 - body.value)
            elif event == "Chatting_HanChatStringToC":
                self.command("lobby", body.chat.member, body.chat.text.message)
            elif event == "Channel_InviteGameToMemberToC":
                inviter = body.member
                allowed = (inviter in self.controllers if self.controllers
                           else self.controller in (None, inviter))
                if (allowed and not self.pending and not self.round_active and not self.follow
                        and self.room_id is None):
                    if not self.controllers and self.controller is None:
                        self.controller = inviter
                    self.pending = "join"
                    self.lobby.say("Channel_ResponseInviteGameToS", member=self.nickname,
                                   inviter=inviter, answer=0)
                    self.lobby.say("Channel_GameJoinRoomToS", member=self.nickname,
                                   room=body.room, password=body.password)
            elif event in ("Channel_GameJoinRoomToC", "Channel_CreateRoomToC") and self.pending:
                self.pending = None
                create_reply, self.create_reply = self.create_reply, None
                try:
                    check(body)
                    if not supported(body.options):
                        raise Failure("The room changed to an unsupported mode.")
                    await self.enter_room(body)
                    self.target = None
                    if create_reply:
                        self.reply(*create_reply, f"I joined room {self.room_id}.")
                except (Failure, OSError, TimeoutError) as error:
                    if create_reply:
                        self.reply(*create_reply, "I could not create or enter the room.")
                    self.try_after = time.monotonic() + 5
                    log.info("Could not enter room: %s", error)

    async def read_whispers(self, reader):
        while line := await reader.readline():
            if line.strip():
                body = json.loads(line)
                if body.get("event") == "whisper":
                    self.command("whisper", body["name"], body["text"])
                elif body.get("event") == "unwatched":
                    self.unwatched = time.monotonic() + UNWATCHED_PAUSE

    async def show_field(self):
        """The launchers of those who sit a game out show every field, or none (PROTOCOL.md of
        the server, section 12)."""
        told = None
        while True:
            await asyncio.sleep(FIELD_PAUSE)
            if (self.board is None or self.seat not in self.players
                    or time.monotonic() < self.unwatched):
                continue
            now = field(self.seat, self.board, self.falling and self.falling.piece, self.marks,
                        self.upcoming, self.preview, self.held, self.inventory)
            if now != told or time.monotonic() > self.shown + 1:
                send_json(self.whisper, op="field", field=b64encode(now).decode())
                told, self.shown = now, time.monotonic()

    async def enter_room(self, reply):
        wire = await Wire.open(reply.game_host, reply.game_port)
        events = wire.events()
        try:
            check(await wire.ask(events, "Room_EnterRoomToC", "Room_EnterRoomToS",
                                 room=reply.room, member=self.nickname, role="v4e", k52e=SHARED_BAG))
        except BaseException:
            wire.close()
            raise
        self.game, self.room_id, self.room_options = wire, reply.room, reply.options
        self.room_changed()
        self.game_reader = asyncio.create_task(self.read_room(wire, events))
        log.info("Entered room %s", self.room_id)

    async def read_room(self, wire, events):
        try:
            async for event, body in events:
                if event == "Room_AddMemberToC":
                    self.members[body.seat] = body.member
                    self.room_host = body.host
                    if body.member == self.nickname:
                        self.seat = body.seat
                    self.room_changed()
                elif event == "Room_DeleteMemberToC":
                    if body.member == self.nickname:
                        if not self.leaving:
                            self.target = self.follow = None
                        return
                    self.members.pop(body.seat, None)
                    self.teams.pop(body.seat, None)
                    self.room_host = body.host
                    self.players.discard(body.seat)
                    self.room_changed()
                elif event == "Room_GetRoomInfoToC":
                    self.room_options = body.info.options
                    self.room_changed()
                elif event == "Room_OrderTypeChangeTeamTetris" and body.team in range(4):
                    self.teams[body.seat] = body.team
                    self.room_changed()
                elif (event == "Room_OrderTypeBasicDataTetris" and not self.round_active
                      and body.seat in self.members and body._3 in range(4)):
                    destination = getattr(body, "_5", body.to)
                    if destination == self.seat:
                        self.teams[body.seat] = body._3
                        self.room_changed()
                elif (event == "Room_OrderTypeTeamSetAutoTetris" and body.seat == self.seat
                      and body.team in range(4) and not self.round_active):
                    self.change_team(body.team)
                elif event == "Chatting_ChatStringToC":
                    self.command("room", body.member, body.k41e)
                elif event == SPEED and body.kind == 6:
                    self.watching = {seat for seat in range(6) if body.seat & (1 << seat)}
                elif event == SPEED and body.kind == 3 and body.seat == self.seat:
                    self.share_board(wire, body.value)
                elif event == "Room_OrderTypeGarbageSendTetris":
                    self.receive_attack(wire, body)
                elif self.item_round and self.seat in self.players and event in ITEM_MESSAGES:
                    self.receive_item_message(wire, event, body)
                elif event == "Room_OrderTypePolyMinoPutTetris" and self.board is not None:
                    if body.seat in self.players and body.seat in self.adaptation.samples:
                        self.adaptation.samples[body.seat].placed.append(time.monotonic())
                elif event == "Room_OrderTypeCheckCollapseTetris" and body.seat != self.seat:
                    if body.seat in self.players and body._2 < len(CLEAR_LINES):
                        total = self.remote_lines.get(body.seat, 0)
                        self.remote_lines[body.seat] = total + CLEAR_LINES[body._2]
                elif event == START:
                    self.begin_round(wire, body)
                elif event == OUT:
                    sample = self.adaptation.samples.get(body.seat)
                    if sample and sample.stopped is None:
                        sample.stopped = time.monotonic()
                    self.players.discard(body.seat)
                elif event == END:
                    self.adaptation.finish(body.reports, self.nickname, time.monotonic())
                    self.end_round()
        finally:
            self.end_round()
            wire.close()
            self.members.clear()
            self.teams.clear()
            self.watching.clear()
            self.game = self.game_reader = self.seat = self.room_id = None
            self.leaving = False
            self.leave_retry_at = 0

    def end_round(self):
        self.round_active = False
        self.item_round = False
        self.board = self.falling = None
        self.held = None
        self.players.clear()
        self.round_teams.clear()
        self.adaptation.samples.clear()
        self.room_changed()
        if self.play:
            self.play.cancel()
            self.play = None

    def begin_round(self, wire, body):
        self.end_round()
        self.round_active = True
        self.players = {seat for seat, name in enumerate(body.players) if name}
        if self.seat not in self.players:
            return
        if not supported(self.room_options) or body.map not in ("", "노맵") or body.random:
            log.info("Room rules changed. Sitting out this round.")
            wire.say(OUT, seat=self.seat, out=1)
            return
        self.board = Board()
        self.round_teams = dict(enumerate(body.teams))
        shared = confirmed_piece_seed(body.cells)
        self.round_bag = self.bag if shared is None else Bag(shared)
        self.round_bag.reset()                     # the desktop removes the local bag at 0x57d020
        self.preview.clear()
        self.item_round = self.room_options[0] == "Y"
        self.inventory.clear()
        self.effects.clear()
        self.reflecting.clear()
        self.upcoming = None
        self.marks.clear()
        self.blind = 0
        self.bomb_at = time.monotonic() + COUNTDOWN + 1
        self.cleared_lines = self.longest_combo = 0
        self.remote_lines = {}
        self.held = None
        self.start_attempt_at = 0
        opponents = {seat: body.players[seat] for seat in self.opponents()}
        self.adaptation.begin(opponents, time.monotonic() + COUNTDOWN)
        self.overflow = False
        self.play = asyncio.create_task(self.play_round(wire, self.seat))

    def receive_attack(self, wire, body):
        lines, hole = body._1, body._2
        if not self.board or body.seat == self.seat:
            return
        if body.seat not in self.opponents() or not 1 <= lines <= 20 or not 0 <= hole < 10:
            return
        if sample := self.adaptation.samples.get(body.seat):
            sample.garbage.append((time.monotonic(), lines))
        if self.seat not in self.players:
            return
        self.raise_field(wire, lines, hole)

    def raise_field(self, wire, lines, hole):
        for _ in range(lines):
            self.overflow |= any(self.board.rows[0])
            self.board = self.board.rise((hole,))
            if self.falling and not self.falling.lift(self.board):
                self.overflow = True
        wire.say("Room_OrderTypeLineUpTetris", _2=self.seat, _3=hole, _4=lines)

    def receive_item_message(self, wire, event, body):
        if event == "Room_OrderTypeSwitchMatrixTetris":
            source, target = body._0, body._1
            if source == self.seat and target in self.opponents():
                visible = body._3
            elif target == self.seat and source in self.opponents():
                visible = body._2
            else:
                return
            if len(visible) != 200:
                return
            self.board = Board(Board().rows[:HIDDEN] +
                               tuple(tuple(visible[i:i + 10]) for i in range(0, 200, 10)))
            self.falling = None
            wire.say("Room_OrderTypeSwitchResultTetris", _0=self.seat, _2=list(visible))
            return
        if body.seat not in self.players or body.seat == self.seat or body._1 != self.seat:
            return
        item = body._2
        if item > 22:
            return
        now = time.monotonic()
        if self.effect_on(12, now) and body.seat in self.opponents() and item != 7:
            self.reflecting.append((now + 1, body.seat, item))
            return
        self.apply_item(wire, item, event == "Room_OrderTypeItemUseTetris" and bool(body._4))

    def effect_on(self, item, now):
        return self.effects.get(item, 0) > now

    def mark_next(self, value):
        if self.upcoming is None or self.upcoming == TON:
            return
        free = [cell for cell in Placement(self.upcoming).cells if cell not in self.marks]
        if free:
            self.marks[free[self.random.below(len(free))]] = value

    def fix_after_item(self):
        if self.falling:
            self.overflow |= not self.falling.lift(self.board)
            self.falling.turn = 0

    def apply_item(self, wire, item, amplified=False):
        wire.say("Room_OrderTypeItemApplyTetris", seat=self.seat, _1=item, _2=int(amplified))
        now = time.monotonic()
        if item in items.SHIELDED and self.effect_on(19, now):
            return
        if item in (0, 1):
            self.raise_field(wire, (item + 1) * (2 if amplified else 1), self.random.below(10))
        elif item == 2:
            self.mark_next(0x2E)
            if amplified:
                self.mark_next(0x2E)
        elif item in items.TIMERS:
            self.effects[item] = now + (5.4 if item == 4 and amplified else items.TIMERS[item])
            if item in (12, 19):
                self.effects.pop(31 - item, None)
        elif item == 9:
            self.blind = 6
        elif item == 14:
            self.upcoming = TON
            self.marks.clear()
        elif item == 20:
            self.effects = {12: self.effects.get(12, 0)}
            self.blind = 0
        elif item != 7:
            self.board = items.effect(self.board, item, amplified)
        self.fix_after_item()

    def use_item(self, wire):
        if not self.inventory:
            return
        item = self.inventory.pop(0)
        if item == 7:
            wire.say("Room_OrderTypeItemRemoveTetris", seat=self.seat, _1=0)
            return
        opponents = sorted(self.opponents())
        if item < 10 and not opponents:
            return
        now = time.monotonic()
        target = self.seat if item >= 10 else opponents[self.random.below(len(opponents))]
        targets = [target]
        if self.effect_on(22, now) and item not in (7, 17, 22):
            team = self.round_teams.get(target, 0)
            others = {seat for seat in self.players if self.round_teams.get(seat) == team} if team else (
                self.players - {self.seat})
            targets = sorted(others - {target}) + targets
        amplified = self.effect_on(21, now)
        for i, seat in enumerate(targets):
            wire.say("Room_OrderTypeItemUseTetris", seat=self.seat, _1=seat, _2=item,
                     _3=0, _4=int(amplified), _5=int(i > 0))
        if self.seat in targets:
            self.apply_item(wire, item, amplified)

    def tick_items(self, wire, now):
        while self.reflecting and self.reflecting[0][0] <= now:
            _, seat, item = self.reflecting.pop(0)
            self.effects.pop(12, None)
            if seat in self.players:
                wire.say("Room_OrderTypeItemReflectTetris", seat=self.seat, _1=seat, _2=item)
        while self.bomb_at <= now:
            self.bomb_at += 1
            if not any(0x27 <= cell <= 0x2E for row in self.board.rows for cell in row):
                continue
            self.board = items.bombs(self.board)
            wire.say("Room_OrderTypeCheckBombTetris", seat=self.seat)
            self.fix_after_item()
    def share_board(self, wire, to):
        if to not in self.members or to == self.seat:
            return
        playing = self.board is not None and self.seat in self.players
        board = self.board if playing else Board()
        held = self.inventory if playing and self.item_round else []
        wire.say("Room_OrderTypeBasicDataTetris", seat=self.seat, _1=int(playing),
                 _2=int(self.round_active), _3=self.round_teams.get(self.seat, 0), _4=len(held),
                 _6=held + [0] * (12 - len(held)),
                 _7=[cell for row in board.rows[HIDDEN:] for cell in row],
                 _8=[cell for row in board.rows[:HIDDEN] for cell in row],
                 _11=255, _12=self.cleared_lines, **board_recipient(to, self.longest_combo))

    def attack(self, wire, seat, lines, kind):
        if lines:
            wire.say("Room_OrderTypeGarbageSendTetris", seat=seat, _1=lines,
                     _2=self.random.below(10), _3=kind)

    async def play_round(self, wire, seat):
        await asyncio.sleep(COUNTDOWN)
        self.preview = deque(self.round_bag.next() for _ in range(LOOKAHEAD))
        self.upcoming = self.preview.popleft()
        kind, marks = self.advance_piece()
        tetrises = tspins = streak = sent = 0
        back_to_back = False
        start = time.monotonic()
        while self.opponents() and not self.overflow:
            falling = self.falling = Falling(kind)
            if not self.board.fits(falling.piece):
                if kind != TON:
                    wire.say("Room_OrderTypePolyMinoPutPieceTetris", seat=seat,
                             **falling.piece.wire(marks))
                break
            if not await self.place(wire, falling, back_to_back, streak):
                if self.falling is None and self.opponents() and not self.overflow:
                    kind, marks = self.advance_piece()
                    continue
                break
            falling = self.falling
            if falling.piece.kind != kind:
                kind, marks = falling.piece.kind, {}
            placement, board = falling.piece, self.board
            self.falling = None
            if kind == TON:
                wire.say("Room_OrderTypeTon10Tetris", seat=seat, _1=placement.x & 0xFFFFFFFF,
                         _2=placement.y & 0xFFFFFFFF)
                self.board = items.crush(board, placement.x, placement.y)
                streak = 0
                kind, marks = self.advance_piece()
                continue
            wire.say("Room_OrderTypePolyMinoPutTetris", seat=seat, **placement.wire(marks))
            field = board.with_piece(placement, marks)
            self.board, clear = field.cleared()
            spin = board.spin(placement, falling.turn)
            tspins += bool(spin)
            kind_clear = clear_kind(clear, spin, back_to_back)
            if kind_clear != NOTHING:
                wire.say("Room_OrderTypeCheckCollapseTetris", seat=seat, _1=int(bool(spin)),
                         _2=kind_clear)
            if clear:
                self.cleared_lines += clear
                tetrises += clear == 4
                streak += 1
                self.longest_combo = max(self.longest_combo, streak - 1)
                back_to_back = clear == 4 or bool(spin)
                elapsed = time.monotonic() - start
                attack = lines_sent(CLEARS, kind_clear, len(self.players), elapsed)
                combo = lines_sent(COMBOS, streak, len(self.players), elapsed)
                self.attack(wire, seat, attack, kind_clear)
                if combo:
                    wire.say("Room_OrderTypeComboTetris", seat=seat, _1=streak - 1, _2=combo)
                    self.attack(wire, seat, combo, 0x80)
                sent += attack + combo
                if self.item_round:
                    self.collect_items(wire, field, streak)
            else:
                streak = 0
            if self.item_round:
                self.blind = max(0, self.blind - 1)
                self.use_item(wire)
            kind, marks = self.advance_piece()
        elapsed = max(time.monotonic() - start, .001)
        # The last one left reports out=0 (the desktop judge), not a top-out.
        out = 1 if self.overflow else 0
        wire.say(OUT, seat=seat, out=out, lines=self.cleared_lines, tetrises=tetrises, tspins=tspins,
                 max_combo=self.longest_combo, time=int(elapsed * 1000),
                 speed=self.cleared_lines * 60 / elapsed, attack_lines=sent,
                 attack_speed=sent * 60 / elapsed)
        self.players.discard(seat)

    def advance_piece(self):
        kind, marks = self.upcoming, self.marks
        self.preview.append(self.round_bag.next())
        self.upcoming = self.preview.popleft()
        self.marks = {}
        return kind, marks

    def collect_items(self, wire, field, combo):
        for row in field.rows:
            if not all(row):
                continue
            for cell in row:
                if 0x10 <= cell <= 0x26 and len(self.inventory) < 6:
                    item = cell - 0x10
                    self.inventory.append(item)
                    wire.say("Room_OrderTypeItemGetTetris", seat=self.seat, _1=item, _2=0)
        if (item := items.roll(combo, self.random)) is not None:
            self.mark_next(item + 0x10)

    def adaptive_target(self, now):
        opponents = self.players & self.adaptation.samples.keys()
        selected = {self.controller} if self.controller else self.controllers
        preferred = {seat for seat in opponents if self.adaptation.samples[seat].name in selected}
        return self.adaptation.target(preferred or opponents, now, self.ppm)

    def change_team(self, team):
        self.teams[self.seat] = team
        self.room_changed()
        self.game.say("Room_OrderTypeChangeTeamTetris", seat=self.seat, team=team)

    def opponents(self):
        own = self.round_teams.get(self.seat, 0)
        return {seat for seat in self.players if seat != self.seat
                and (not own or self.round_teams.get(seat) != own)}

    def hold_piece(self, current):
        if self.held is None:
            if not self.preview:
                return None
            replacement = self.upcoming
            self.held = current
            self.upcoming = self.preview.popleft()
            self.preview.append(self.round_bag.next())
            return replacement
        replacement = self.held
        self.held = current
        return replacement

    async def place(self, wire, falling, chain, streak):
        last = at = born = time.monotonic()
        pace, power = self.adaptive_target(born)
        planned, keys = None, ()
        external = self.engine and self.room_options[0] == "N"
        held_this_piece = False
        while self.opponents() and not self.overflow and self.falling is falling:
            now = time.monotonic()
            if self.item_round:
                self.tick_items(wire, now)
            dark = self.item_round and self.effect_on(4, now)
            upcoming = self.upcoming if not self.blind and self.upcoming != TON else None
            board, piece = self.board, falling.piece
            if (board, piece, upcoming, dark) != planned:
                if dark:
                    answer = None
                elif piece.kind == TON:
                    answer = board.landing(piece), ("drop",)
                else:
                    answer = None
                    if external:
                        if held_this_piece or upcoming is None:
                            answer = await self.engine.suggest(
                                board, piece, upcoming, falling.turn, streak, chain)
                        else:
                            queue = [self.upcoming, *self.preview]
                            advice = await self.engine.advise(
                                board, piece.kind, queue, self.held, falling.turn, streak, chain)
                            if board is not self.board or self.falling is not falling:
                                continue
                            if advice is not None:
                                use_hold, target, target_keys = advice
                                if use_hold:
                                    replacement = self.hold_piece(piece.kind)
                                    if replacement is not None and replacement == target.kind:
                                        falling = Falling(replacement)
                                        self.falling = falling
                                        piece = falling.piece
                                        held_this_piece = True
                                        last = at = born = time.monotonic()
                                        upcoming = (self.upcoming if not self.blind
                                                    and self.upcoming != TON else None)
                                        answer = (target, target_keys)
                                else:
                                    answer = (target, target_keys)
                        if board is not self.board or self.falling is not falling:
                            continue
                    if answer is None:
                        answer = await asyncio.to_thread(model.plan, board, piece, power=power,
                                                         upcoming=upcoming, players=len(self.players),
                                                         chain=chain, turn=falling.turn)
                if board is not self.board or piece != falling.piece or self.falling is not falling:
                    continue
                planned = board, piece, upcoming, dark
                keys = answer[1] if answer else ()
            now = time.monotonic()
            action = None
            if keys and now >= at and (keys[0] != "drop" or now - born >= 60 / pace):
                action, keys = keys[0], keys[1:]
                at = now + (.033 if action == "down" else .075)
            other_lines = [count for other, count in self.remote_lines.items() if other in self.players]
            level = min(14, max([self.cleared_lines, *other_lines]) // 10)
            if self.item_round:
                if self.effect_on(3, now):
                    level += max(2, 5 - level // 2)
                if self.effect_on(18, now):
                    level -= 1 if level < 4 else 3
                level = min(14, level)
            expected = board.control(piece, action) if action and action != "drop" else None
            if falling.step(board, now - last, level, action):
                return True
            if expected == falling.piece:
                planned = board, falling.piece, upcoming, dark
            last = now
            await asyncio.sleep(.015)
        return False
