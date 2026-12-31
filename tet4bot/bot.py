"""Lobby, room and chat handling for an ordinary Tet4 player."""

import asyncio
import json
import logging
import time
from random import Random

from . import model
from .adaptive import Adaptation
from .attack import CLEARS, CLEAR_LINES, COMBOS, NOTHING, clear_kind, lines_sent
from .engine import HIDDEN, Bag, Board, Falling, plan
from .protocol import Failure, Wire, board_recipient, check, directory, json_request, send_json

log = logging.getLogger("tet4bot")
START = "Room_OrderTypeLetsGameStartOkTetris"
END = "Room_OrderTypeLetsGameEndTetrisToC"
OUT = "Room_OrderTypeIWillDieTetris"
SPEED = "Room_OrderTypeSetSpeedLevelTetris"
COUNTDOWN = 3
PRESETS = {"easy": 22, "normal": 42, "hard": 65}
MODES = ("classic", "model")
USAGE = ("play", "join ROOM", "follow NICK", "stop", "leave", "create [auto]", "start",
         "mode classic/model", "level easy/normal/hard", "speed PPM", "status", "claim", "release",
         "help")
COMMANDS = frozenset(entry.split()[0] for entry in USAGE)
HELP = "Commands: " + " | ".join(USAGE)
OPTIONS = "N000MNN"


def supported(options):
    return len(options) >= 5 and options[:3] == "N00" and options[4] == "M"


class Bot:
    def __init__(self, host, channel, account, nick, controllers=(), tls=True, seed=0,
                 level="normal", speed=None, mode="classic"):
        self.host, self.channel, self.account, self.nickname = host, channel, account, nick
        self.controllers = set(controllers)
        self.controller = None
        self.online_members = set()
        self.public_reply_at = 0
        self.tls = tls
        self.level, self.ppm = level, speed or PRESETS[level]
        self.model_limit = speed or 120
        self.mode = mode
        self.bag = Bag(seed)
        self.holes = Random(seed + 1)
        self.rooms, self.members, self.players, self.watching = {}, {}, set(), set()
        self.room_id = self.seat = None
        self.room_options, self.room_host = "", ""
        self.lobby = self.game = self.whisper = None
        self.game_reader = self.play = None
        self.target = self.follow = self.pending = None
        self.leaving = self.round_active = False
        self.auto_starter = self.create_reply = None
        self.cooldown = {}
        self.room_refresh_at = 0
        self.try_after = 0
        self.board = self.falling = None
        self.cleared_lines = self.longest_combo = 0
        self.remote_lines = {}
        self.adaptation = Adaptation()
        self.overflow = False

    async def run(self, password, register=False):
        tasks = []
        try:
            _, writer, account = await json_request(
                self.host, self.tls, op="register" if register else "login",
                name=self.account, password=password)
            writer.close()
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
                self.read_lobby(events), self.read_whispers(reader), self.follow_loop())]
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
        if command == "play" and not args:
            command, args = "create", ["auto"]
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
            if command != "claim":
                result = f"{who} now controls this bot. {result}"
        if result is None:
            result = HELP if source == "whisper" else f"Prefix commands with !bot. {HELP}"
        self.reply(source, who, result)

    def release_control(self):
        self.controller = None
        self.follow = self.target = self.auto_starter = self.create_reply = None
        self.public_reply_at = 0

    def act(self, command, args, source, who):
        value = args[0] if len(args) == 1 else ""
        if command in {"join", "follow", "level", "speed"} and not value:
            return None
        if command == "claim" and not args and not self.controllers:
            return f"{who} now controls this bot."
        if command == "release" and not args and who == self.controller:
            self.release_control()
            return "Control released. Anyone on this channel can control the bot."
        if command == "join":
            if not value.isascii() or not value.isdecimal() or not 1 <= int(value) <= 100:
                raise Failure("Use a room number from 1 to 100.")
            number = int(value)
            self.available(number, waiting=True)
            self.follow, self.target, self.try_after = None, number, 0
            self.auto_starter = None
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
            self.auto_starter = None
            room = self.followed_room()
            if room is None:
                return f"Following {value} on this channel; I will join when they enter an eligible room."
            try:
                self.available(room.room)
            except Failure as error:
                return f"Following {value}, but I cannot enter room {room.room} yet: {error}"
            return f"Following {value} on this channel; I will join room {room.room}."
        if command == "stop" and not args:
            self.follow, self.target = None, None
            self.auto_starter = None
            return "Following and automatic start cleared."
        if command == "leave" and not args:
            self.follow, self.target = None, 0
            self.auto_starter = None
            return "Returning to the lobby after the current round."
        if command == "create" and (not args or args == ["auto"]):
            if self.room_id is not None or self.pending:
                raise Failure("Leave the current room first.")
            self.follow, self.target, self.pending = None, None, "create"
            self.create_reply = source, who
            self.auto_starter = who if args else None
            self.lobby.say("Channel_AutoEnterRoomToS", member=self.nickname, room=0xFFFFFFFF,
                           title="Tet4 Bot", options=OPTIONS, limit=6, k200e="G", **self.channel_fields)
            if args:
                return f"Creating a public No Item room; I'll start when {who} joins."
            return "Creating a public No Item room."
        if command == "start" and not args:
            self.start_round()
            return "Starting the round."
        if command == "mode":
            if value not in MODES:
                raise Failure("Choose classic or model.")
            if self.round_active:
                raise Failure("Wait until the round ends to change mode.")
            self.mode = value
            return f"Mode: {self.mode}."
        if command == "level":
            if value not in PRESETS:
                raise Failure("Choose easy, normal or hard.")
            self.level, self.ppm = value, PRESETS[value]
            return f"Classic level: {self.level}, {self.ppm} pieces/min."
        if command == "speed":
            if not value.isascii() or not value.isdecimal() or not 10 <= int(value) <= 120:
                raise Failure("Set a speed from 10 to 120 pieces/min.")
            self.ppm = self.model_limit = int(value)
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
            pace = (f"model, adaptive up to {self.model_limit}" if self.mode == "model"
                    else f"classic, {self.level}, {self.ppm}")
            return f"Tet4 Bot: {where}, {pace} pieces/min{following}. Controller: {control}."
        return None

    def start_round(self):
        if not self.game or self.room_host != self.nickname or self.seat is None:
            raise Failure("Only the room host can start.")
        if self.round_active or not supported(self.room_options):
            raise Failure("Wait for a plain No Item round.")
        players = [self.members.get(seat, "") if seat not in self.watching else ""
                   for seat in range(6)]
        if sum(bool(member) for member in players) < 2:
            raise Failure("The room needs at least two players.")
        self.game.say("Room_OrderTypeLetsGameStartTetris", seat=self.seat,
                      players=players, teams=[0] * 6, map="노맵", _5=1)
        self.auto_starter = None

    def available(self, number, waiting=False):
        room = self.rooms.get(number)
        if room is None or not room.state:
            raise Failure("That room is not in the lobby.")
        if not supported(room.options):
            raise Failure("Choose No Item, without teams or a map.")
        if room.private or room.options[6:7] == "F":
            raise Failure("Choose a public room without a password.")
        if not waiting and (room.playing or len(room.players) >= room.limit):
            raise Failure("That room is playing or full.")
        return room

    async def follow_loop(self):
        while True:
            if not self.pending and not self.round_active and time.monotonic() >= self.try_after:
                self.navigate()
            self.refresh_rooms_if_due()
            await asyncio.sleep(.35)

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
            if not self.leaving:
                self.leaving = True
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
                        self.auto_starter = None
                        self.reply(*create_reply, "I could not create or enter the room.")
                    self.try_after = time.monotonic() + 5
                    log.info("Could not enter room: %s", error)

    async def read_whispers(self, reader):
        while line := await reader.readline():
            if line.strip():
                body = json.loads(line)
                if body.get("event") == "whisper":
                    self.command("whisper", body["name"], body["text"])

    async def enter_room(self, reply):
        wire = await Wire.open(reply.game_host, reply.game_port)
        events = wire.events()
        try:
            check(await wire.ask(events, "Room_EnterRoomToC", "Room_EnterRoomToS",
                                 room=reply.room, member=self.nickname, role="v4e"))
        except BaseException:
            wire.close()
            raise
        self.game, self.room_id, self.room_options = wire, reply.room, reply.options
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
                    if body.member == self.auto_starter and body.seat not in self.watching:
                        try:
                            self.start_round()
                        except Failure as error:
                            log.info("Could not start automatically: %s", error)
                elif event == "Room_DeleteMemberToC":
                    if body.member == self.nickname:
                        if not self.leaving:
                            self.target = self.follow = None
                        return
                    self.members.pop(body.seat, None)
                    self.room_host = body.host
                    self.players.discard(body.seat)
                elif event == "Room_GetRoomInfoToC":
                    self.room_options = body.info.options
                elif event == "Chatting_ChatStringToC":
                    self.command("room", body.member, body.k41e)
                elif event == SPEED and body.kind == 6:
                    self.watching = {seat for seat in range(6) if body.seat & (1 << seat)}
                elif event == SPEED and body.kind == 3 and body.seat == self.seat:
                    self.share_board(wire, body.value)
                elif event == "Room_OrderTypeGarbageSendTetris":
                    self.receive_attack(wire, body)
                elif (event == "Room_OrderTypePolyMinoPutTetris"
                      and self.mode == "model" and self.board is not None):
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
            self.watching.clear()
            self.game = self.game_reader = self.seat = self.room_id = None
            self.leaving = False
            self.auto_starter = None

    def end_round(self):
        self.round_active = False
        self.board = self.falling = None
        self.players.clear()
        self.adaptation.samples.clear()
        if self.play:
            self.play.cancel()
            self.play = None

    def begin_round(self, wire, body):
        self.end_round()
        self.round_active = True
        self.players = {seat for seat, name in enumerate(body.players) if name}
        if self.seat not in self.players:
            return
        if not supported(self.room_options) or body.map not in ("", "노맵") or body.random or any(body.teams):
            log.info("Room rules changed. Sitting out this round.")
            wire.say(OUT, seat=self.seat, out=1)
            return
        self.board = Board()
        self.cleared_lines = self.longest_combo = 0
        self.remote_lines = {}
        if self.mode == "model":
            opponents = {seat: body.players[seat] for seat in self.players - {self.seat}}
            self.adaptation.begin(opponents, time.monotonic() + COUNTDOWN)
        self.overflow = False
        self.play = asyncio.create_task(self.play_round(wire, self.seat))

    def receive_attack(self, wire, body):
        lines, hole = body._1, body._2
        if not self.board or body.seat == self.seat:
            return
        if body.seat not in self.players or not 1 <= lines <= 20 or not 0 <= hole < 10:
            return
        if sample := self.adaptation.samples.get(body.seat):
            sample.garbage.append((time.monotonic(), lines))
        if self.seat not in self.players:
            return
        for _ in range(lines):
            self.overflow |= any(self.board.rows[0])
            self.board = self.board.rise((hole,))
            if self.falling and not self.falling.lift(self.board):
                self.overflow = True
        wire.say("Room_OrderTypeLineUpTetris", _2=self.seat, _3=hole, _4=lines)

    def share_board(self, wire, to):
        if to not in self.members or to == self.seat:
            return
        playing = self.board is not None and self.seat in self.players
        board = self.board if playing else Board()
        wire.say("Room_OrderTypeBasicDataTetris", seat=self.seat, _1=int(playing),
                 _2=int(self.round_active), _6=[0] * 12,
                 _7=[cell for row in board.rows[HIDDEN:] for cell in row],
                 _8=[cell for row in board.rows[:HIDDEN] for cell in row],
                 _11=255, _12=self.cleared_lines, **board_recipient(to, self.longest_combo))

    def attack(self, wire, seat, lines, kind):
        if lines:
            wire.say("Room_OrderTypeGarbageSendTetris", seat=seat, _1=lines,
                     _2=self.holes.randrange(10), _3=kind)

    async def play_round(self, wire, seat):
        await asyncio.sleep(COUNTDOWN)
        kind, upcoming = self.bag.next(), self.bag.next()
        tetrises = tspins = streak = sent = 0
        back_to_back = False
        start = time.monotonic()
        while self.players - {seat} and not self.overflow:
            falling = self.falling = Falling(kind)
            if not self.board.fits(falling.piece):
                wire.say("Room_OrderTypePolyMinoPutPieceTetris", seat=seat, **falling.piece.wire())
                break
            if not await self.place(falling, upcoming, seat, back_to_back):
                break
            placement, board = falling.piece, self.board
            self.falling = None
            wire.say("Room_OrderTypePolyMinoPutTetris", seat=seat, **placement.wire())
            self.board, clear = board.lock(placement)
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
            else:
                streak = 0
            kind, upcoming = upcoming, self.bag.next()
        elapsed = max(time.monotonic() - start, .001)
        wire.say(OUT, seat=seat, out=1, lines=self.cleared_lines, tetrises=tetrises, tspins=tspins,
                 max_combo=self.longest_combo, time=int(elapsed * 1000),
                 speed=self.cleared_lines * 60 / elapsed, attack_lines=sent,
                 attack_speed=sent * 60 / elapsed)
        self.players.discard(seat)
    def adaptive_target(self, now):
        opponents = self.players & self.adaptation.samples.keys()
        selected = {self.controller} if self.controller else self.controllers
        preferred = {seat for seat in opponents if self.adaptation.samples[seat].name in selected}
        return self.adaptation.target(preferred or opponents, now, self.model_limit)

    async def place(self, falling, upcoming, seat, chain):
        last = at = born = time.monotonic()
        model_mode = self.mode == "model"
        pace, power = self.adaptive_target(born) if model_mode else (self.ppm, 0)
        planned, keys = None, ()
        while self.players - {seat} and not self.overflow:
            board, piece = self.board, falling.piece
            if (board, piece) != planned:
                if model_mode:
                    answer = await asyncio.to_thread(model.plan, board, piece, power=power,
                                                     upcoming=upcoming, players=len(self.players),
                                                     chain=chain, turn=falling.turn)
                else:
                    answer = await asyncio.to_thread(plan, board, piece, upcoming, self.level)
                if board is not self.board or piece != falling.piece:
                    continue
                planned = board, piece
                keys = answer[1] if answer else ()
            now = time.monotonic()
            action = None
            ppm = min(pace, self.model_limit) if model_mode else self.ppm
            if keys and now >= at and (keys[0] != "drop" or now - born >= 60 / ppm):
                action, keys = keys[0], keys[1:]
                at = now + (.033 if action == "down" else .075)
            other_lines = [count for other, count in self.remote_lines.items() if other in self.players]
            level = min(14, max([self.cleared_lines, *other_lines]) // 10)
            expected = board.control(piece, action) if action and action != "drop" else None
            if falling.step(board, now - last, level, action):
                return True
            if expected == falling.piece:
                planned = board, falling.piece
            last = now
            await asyncio.sleep(.015)
        return False
