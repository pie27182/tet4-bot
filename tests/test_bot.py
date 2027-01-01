import asyncio
import os
import sys
import time
import unittest
from collections import deque
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from tests.support import ServerTest
from tet4bot import items, model
from tet4bot.adaptive import Adaptation
from tet4bot.attack import CLEARS, COMBOS, clear_kind, lines_sent
from tet4bot.credentials import (credential_path, load_password, password_for, save_password)
from tet4bot.bot import Bot, OUT, START
from tet4bot.engine import Bag, Board, Falling, GameRandom, Placement, plan
from tet4bot.protocol import (SHARED_BAG, Failure, board_recipient, confirmed_piece_seed,
                             json_request, send_json)
from tet4bot.tbp import Engine, reachable
from tet4bot.watched import LAYOUT, field


class EngineTest(unittest.TestCase):
    def test_desktop_game_rng(self):
        rng = GameRandom(1)
        self.assertEqual([rng.below(32768) for _ in range(5)], [41, 18467, 6334, 26500, 19169])

    def test_seeded_bag_matches_the_desktop_runtime_trace(self):
        bag = Bag(0)
        pieces = []
        for i in range(28):
            if i in (11, 16):
                bag.random.next()
            pieces.append(str(bag.next()))
        self.assertEqual("".join(pieces), "3451620153264036201546142530")
        self.assertIsNone(confirmed_piece_seed(b"T4Q?\0\0\0\0"))
        confirmed = confirmed_piece_seed(b"T4Q!\0\0\0\0")
        self.assertEqual(confirmed, 0)
        shared = Bag(confirmed)
        self.assertEqual("".join(str(shared.next()) for _ in range(10)), "3451620153")

    def test_marked_cells_rotate_and_can_be_collected(self):
        falling = Placement(0, rotation=1, x=3, y=12)
        cells = falling.wire({(1, 0): 0x13})["_2"]
        self.assertEqual(cells[6], 0x13)
        board = Board().with_piece(falling, {(1, 0): 0x13})
        self.assertEqual(board.rows[33][5], 0x13)
        self.assertEqual(items.effect(board, 5).rows[33][5], 0x0B)
        self.assertEqual(items.effect(board, 17).rows, Board().rows)

    def test_external_suggestions_cannot_bypass_tet4_controls(self):
        board = Board()
        spawn = Placement(0)
        move = {"location": {"type": "T", "orientation": "north", "x": 1, "y": 0},
                "spin": "none"}
        piece, keys = reachable(board, spawn, 0, [move])
        self.assertIn((piece, keys), tuple(board.plans(spawn)))
        move["location"]["x"] = -1
        self.assertIsNone(reachable(board, spawn, 0, [move]))

    def test_follow_refreshes_room_list_and_navigates_to_target(self):
        bot = Bot("127.0.0.1", 1, "bot", "Tet4Bot", tls=False)
        bot.follow = "captain"
        bot.channel_fields = dict(game_id="TET4", sub_id="arena", channel_id="channel")

        class Lobby:
            def __init__(self):
                self.sent = []

            def say(self, name, **fields):
                self.sent.append((name, fields))

        bot.lobby = Lobby()
        bot.refresh_rooms_if_due()
        self.assertEqual(bot.lobby.sent[0][0], "Channel_GetRoomListToS")

        bot.rooms = {12: SimpleNamespace(
            room=12, state=True, options="N000MNN", private=False,
            playing=False, limit=6,
            players=[SimpleNamespace(member="captain")],
        )}
        bot.navigate()
        self.assertEqual(bot.pending, "join")
        self.assertEqual(bot.lobby.sent[-1], (
            "Channel_GameJoinRoomToS",
            dict(member="Tet4Bot", room=12),
        ))

    def test_follow_explains_waiting_and_ineligible_rooms(self):
        bot = Bot("127.0.0.1", 1, "bot", "Tet4Bot", tls=False)
        bot.online_members = {"captain", "John1"}
        with self.assertRaises(Failure) as raised:
            bot.act("follow", ["john"], "whisper", "owner")
        self.assertIn("Did you mean John1?", str(raised.exception))
        reply = bot.act("follow", ["captain"], "whisper", "owner")
        self.assertIn("will join when they enter an eligible room", reply)
        self.assertIn("waiting for a room", bot.act("status", [], "whisper", "owner"))

        bot.rooms = {7: SimpleNamespace(
            room=7, state=True, options="R000MNN", private=False,
            playing=False, limit=6,
            players=[SimpleNamespace(member="captain")],
        )}
        reply = bot.act("follow", ["captain"], "whisper", "owner")
        self.assertIn("cannot enter room 7", reply)
        self.assertIn("No Item", reply)
        self.assertIn("room 7:", bot.act("status", [], "whisper", "owner"))

        bot.rooms[7].options = "N000MNN"
        reply = bot.act("follow", ["captain"], "whisper", "owner")
        self.assertIn("will join room 7", reply)
        self.assertIn("room 7)", bot.act("status", [], "whisper", "owner"))

    def test_leave_waits_only_for_an_active_round(self):
        class Lobby:
            def __init__(self):
                self.sent = []

            def say(self, name, **fields):
                self.sent.append((name, fields))

        class Game:
            def __init__(self):
                self.sent = []

            def say(self, name, **fields):
                self.sent.append((name, fields))

        bot = Bot("127.0.0.1", 1, "bot", "Tet4Bot", tls=False)
        bot.lobby, bot.game = Lobby(), Game()
        bot.follow = "captain"
        bot.round_active = False
        assert bot.act("leave", [], "whisper", "owner") == "Leaving for the lobby."
        assert bot.target == 0 and bot.leaving
        assert bot.game.sent == [("Room_ExitRoomToS", {"member": "Tet4Bot"})]
        bot.leaving = False
        bot.game.sent.clear()
        bot.follow = "captain"
        bot.round_active = True
        reply = bot.act("leave", [], "whisper", "owner")
        assert "after the current round" in reply
        assert bot.target == 0 and not bot.leaving
        assert bot.game.sent == []

    def test_defaults_are_strong_adaptive_model_and_auto_start(self):
        bot = Bot("127.0.0.1", 1, "bot", "Tet4Bot", tls=False)
        self.assertEqual((bot.ppm, bot.auto_start), (120, True))
        self.assertFalse(hasattr(bot, "mode"))

    def test_generated_password_is_private_saved_and_reused(self):
        old = os.environ.pop("TET4_BOT_PASSWORD", None)
        try:
            with TemporaryDirectory() as directory:
                password, register, should_save = password_for(
                    "tet4server.duckdns.org", "bot4test", root=directory)
                self.assertTrue(register and should_save)
                self.assertGreaterEqual(len(password), 24)
                path = save_password("tet4server.duckdns.org", "bot4test", password,
                                     root=directory)
                self.assertEqual(path, credential_path("tet4server.duckdns.org", "bot4test",
                                                       root=directory))
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
                self.assertEqual(load_password("tet4server.duckdns.org", "bot4test",
                                               root=directory), password)
                again = password_for("tet4server.duckdns.org", "bot4test", root=directory)
                self.assertEqual(again, (password, False, False))
                other = save_password("tet4server.duckdns.org", "bot5test", "another-password",
                                      root=directory)
                self.assertNotEqual(other, path)
                self.assertEqual(load_password("tet4server.duckdns.org", "bot4test",
                                               root=directory), password)
                os.environ["TET4_BOT_PASSWORD"] = "env-password"
                self.assertEqual(password_for("tet4server.duckdns.org", "bot4test",
                                              root=directory),
                                 ("env-password", False, True))
        finally:
            os.environ.pop("TET4_BOT_PASSWORD", None)
            if old is not None:
                os.environ["TET4_BOT_PASSWORD"] = old

    def test_hold_swaps_the_piece_and_preserves_the_queue(self):
        bot = Bot("127.0.0.1", 1, "bot", "Tet4Bot", tls=False)
        bot.round_bag = Bag(7)
        bot.preview = deque(bot.round_bag.next() for _ in range(10))
        bot.upcoming = bot.preview.popleft()
        first, after_first, held = bot.upcoming, bot.preview[0], 4
        self.assertEqual(bot.hold_piece(0), first)
        self.assertEqual((bot.held, bot.upcoming), (0, after_first))
        self.assertEqual(bot.hold_piece(held), 0)
        self.assertEqual((bot.held, bot.upcoming), (held, after_first))

    def test_seed_and_search_are_repeatable(self):
        first, second = Bag(7), Bag(7)
        order = [first.next() for _ in range(14)]
        self.assertEqual(order, [second.next() for _ in range(14)])
        self.assertEqual(set(order[:7]), set(range(7)))
        self.assertEqual(set(order[7:]), set(range(7)))
        for level in ("easy", "normal", "hard"):
            board = Board()
            spawn = Placement(order[0])
            piece, keys = plan(board, spawn, order[1], level)
            self.assertEqual((piece, keys), plan(board, spawn, order[1], level))
            live = Falling(order[0])
            for action in keys[:-1]:
                self.assertFalse(live.step(board, .033, 0, action))
            self.assertEqual("drop", keys[-1])
            self.assertTrue(live.step(board, .033, 0, keys[-1]))
            self.assertEqual(live.piece, piece)
            self.assertTrue(board.fits(piece))
            self.assertFalse(board.fits(Placement(piece.kind, piece.rotation, piece.x, piece.y + 1)))

    def test_the_field_for_those_who_watch(self):
        board = Board().rise((3,))
        shown = LAYOUT.unpack(field(2, board, Placement(1, 0, 3, -1), {}, 2, deque([0] * 9), None, [5]))
        mark, _, first, seat, cells, piece, x, y, following, hold, items_, count, last = shown
        self.assertEqual((mark, first, seat, x, y, count, last), (b"HOC2", 1, 2, 3, -1, 1, 1))
        self.assertEqual(cells, bytes(190) + bytes([15] * 3 + [0] + [15] * 6))
        self.assertEqual((sum(map(bool, piece)), following[:16].count(5), hold), (4, 4, bytes(16)))

    def test_four_lines_are_cleared(self):
        rows = Board().rows[:-4] + ((1,) * 4 + (0,) + (1,) * 5,) * 4
        board = Board(rows)
        piece, _ = plan(board, Placement(2), 1, "normal")
        after, lines = board.lock(piece)
        self.assertEqual(lines, 4)
        self.assertEqual(after.rows, Board().rows)

    def test_model_scores_and_reachable_moves(self):
        # Reference output from sample.keras's float32 tensors.
        for features, expected in (((0, 0, 0, 0), 63.022305), ((1, 0, 4, 16), 67.89586),
                                   ((0, 7, 9, 36), 14.680106), ((4, 0, 0, 0), 59.74088)):
            self.assertAlmostEqual(model.score(features), expected, delta=.0001)
        board = Board().rise((3, 5))
        spawn = Placement(0)
        move = model.plan(board, spawn)
        self.assertIn(move, tuple(board.plans(spawn)))
        self.assertEqual(move, model.plan(board, spawn))

    def test_strong_policy_executes_a_tet4_spin_double(self):
        lower = ("0000010000", "1110001111", "1111011111")
        board = Board(Board().rows[:-3] + tuple(tuple(map(int, row)) for row in lower))
        falling = Falling(0)
        piece, keys = model.plan(board, falling.piece, upcoming=2, players=2)
        for action in keys[:-1]:
            self.assertFalse(falling.step(board, .033, 0, action))
        self.assertTrue(falling.step(board, .033, 0, keys[-1]))
        self.assertEqual(falling.piece, piece)
        spin = board.spin(piece, falling.turn)
        _, lines = board.lock(piece)
        self.assertEqual((spin, lines), (2, 2))
        self.assertEqual(clear_kind(lines, spin, False), 6)
        self.assertEqual(lines_sent(CLEARS, clear_kind(lines, spin, True), 2, 0), 5)

    def test_model_learns_by_opponent_and_uses_live_pressure(self):
        adaptive = Adaptation()
        adaptive.begin({1: "quiet", 2: "fast"}, start=0)
        adaptive.samples[1].placed.extend([2, 6, 10, 14, 18])
        adaptive.samples[2].placed.extend(range(20))
        pace, power = adaptive.target({2}, now=20, limit=120)
        adaptive.samples[2].garbage.extend([(7, 4), (13, 5), (19, 4)])
        self.assertGreater(adaptive.target({2}, now=20, limit=120)[1], power)
        self.assertGreater(pace, adaptive.target({1}, now=20, limit=120)[0])
        self.assertEqual(adaptive.target({2}, now=20, limit=42)[0], 42)
        self.assertEqual(adaptive.target({1}, now=40, limit=120)[0], 10)

        def result(name, rank, void=False):
            return SimpleNamespace(member=name, rank=rank, left=False, void=void)

        adaptive.finish([result("fast", 1), result("bot", 2), result("quiet", 3)], "bot", 20)
        self.assertGreater(adaptive.memory["fast"].correction, 0)
        self.assertLess(adaptive.memory["quiet"].correction, 0)
        adaptive.begin({0: "quiet", 1: "fast", 2: "new"}, start=100)
        fresh = adaptive.target({2}, now=100, limit=120)
        self.assertGreater(adaptive.target({1}, now=100, limit=120)[1], fresh[1])
        self.assertLess(adaptive.target({0}, now=100, limit=120)[0], fresh[0])
        adaptive.finish([result("fast", 2), result("bot", 1, void=True)], "bot", 110)
        self.assertEqual(adaptive.memory["fast"].rounds, 1)

    def test_gravity_and_lock_use_time(self):
        board = Board()
        live = Falling(1)
        self.assertFalse(live.step(board, .2, 0))
        self.assertEqual(live.piece.y, -2)
        self.assertFalse(live.step(board, .9, 0))
        self.assertFalse(live.step(board, .11, 0))
        self.assertEqual(live.piece.y, -1)
        live.piece = board.landing(live.piece)
        self.assertFalse(live.step(board, .01, 0))
        self.assertFalse(live.step(board, .49, 0))
        self.assertTrue(live.step(board, .02, 0))

    def test_normal_attack_tables(self):
        self.assertEqual(lines_sent(CLEARS, 3, 2, 10), 4)
        self.assertEqual(lines_sent(CLEARS, 4, 2, 75), 6)
        self.assertEqual(lines_sent(COMBOS, 5, 6, 10), 1)


class BotTest(ServerTest):
    async def eventually(self, predicate):
        async with asyncio.timeout(7):
            while not predicate():
                await asyncio.sleep(.035)

    async def test_external_engine_over_tbp_stdio(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "engine"
            path.write_text(f"#!{sys.executable}\n" + """
import json
import sys

def send(**message):
    print(json.dumps(message), flush=True)

send(type="info", name="fixture")
for line in sys.stdin:
    event = json.loads(line)
    if event["type"] == "rules":
        send(type="ready")
    elif event["type"] == "start":
        assert event["queue"] == ["T", "O"] and len(event["board"]) == 40
    elif event["type"] == "suggest":
        send(type="suggestion", moves=[{"location": {"type": "T", "orientation": "north",
                                                    "x": 1, "y": 0}, "spin": "none"}])
""")
            path.chmod(0o700)
            engine = Engine(str(path))
            self.addAsyncCleanup(engine.close)
            board = Board()
            spawn = Placement(0)
            answer = await engine.suggest(board, spawn, 1, 0, 0, False)
            self.assertIn(answer, tuple(board.plans(spawn)))

    async def test_engine_can_hold_the_current_piece_for_the_next_piece(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "engine"
            path.write_text(f"#!{sys.executable}\n" + """
import json
import sys

def send(**message):
    print(json.dumps(message), flush=True)

send(type="info", name="fixture")
for line in sys.stdin:
    event = json.loads(line)
    if event["type"] == "rules":
        send(type="ready")
    elif event["type"] == "start":
        assert event["queue"] == ["T", "I", "O"] and event["hold"] is None
    elif event["type"] == "suggest":
        send(type="suggestion", moves=[{"location": {"type": "I", "orientation": "north",
                                                    "x": 6, "y": 0}, "spin": "none"}])
""")
            path.chmod(0o700)
            engine = Engine(str(path))
            self.addAsyncCleanup(engine.close)
            advice = await engine.advise(Board(), 0, [2, 1], None, 0, 0, False)
            self.assertIsNotNone(advice)
            use_hold, piece, keys = advice
            self.assertTrue(use_hold)
            self.assertEqual(piece.kind, 2)
            self.assertEqual(keys[-1], "drop")

    async def test_real_server_chat_follow_and_game(self):
        controller = await self.player("captain")
        stranger = await self.player("stranger")
        room = await controller.create_room(options="N000MNN", limit=3)
        bot = Bot(self.host, 1, "botaccount", "Tet4Bot", ["captain"], tls=False)
        bot.auto_start = False
        running = asyncio.create_task(bot.run("test-pass-2", register=True))
        self.addAsyncCleanup(self.stop, running)
        await self.eventually(lambda: room in bot.rooms and bot.whisper)
        stranger.lobby.say("Chatting_HanChatStringToS", chat=dict(text=dict(message="!bot leave")))
        await asyncio.sleep(.15)
        self.assertIsNone(bot.target)
        # Lobby, room and whisper are each handled on their own authenticated connection.
        controller.lobby.say("Chatting_HanChatStringToS",
                             chat=dict(text=dict(message="!bot follow captain")))
        await self.eventually(lambda: bot.room_id == room and bot.seat is not None)
        await asyncio.sleep(.55)
        controller.room.say("Chatting_ChatStringToS", k41e="!bot speed 80")
        await self.eventually(lambda: bot.ppm == 80)
        await asyncio.sleep(.55)
        _, wire, _ = await json_request(self.host, False, op="friends", name="captain",
                                             ticket=(await self.ticket("captain")))
        self.addCleanup(wire.close)
        send_json(wire, op="whisper", name="Tet4Bot", text="!bot speed 120")
        await self.eventually(lambda: bot.ppm == 120)
        await stranger.join_room(room)
        controller.room.say("Room_OrderTypeLetsGameStartTetris",
                            players=["captain", "Tet4Bot", "", "", "", ""], teams=[0] * 6)
        await controller.room.hear(START)
        piece = await controller.room.hear("Room_OrderTypePolyMinoPutTetris")
        self.assertEqual((piece.seat, sum(bool(cell) for cell in piece._2)), (1, 4))
        board = await stranger.room.hear("Room_OrderTypeBasicDataTetris")
        self.assertEqual((board.seat, len(board._7), len(board._8)), (1, 200, 200))
        for field, value in board_recipient(2, 0).items():
            self.assertEqual(getattr(board, field), value)
        controller.room.say("Room_OrderTypeGarbageSendTetris", seat=0, _1=2, _2=4, _3=2)
        risen = await controller.room.hear("Room_OrderTypeLineUpTetris")
        self.assertEqual((risen._2, risen._3, risen._4), (1, 4, 2))
        self.assertEqual(bot.board.rows[-1], (15, 15, 15, 15, 0, 15, 15, 15, 15, 15))
        await controller.die()
        done = await controller.room.hear(OUT)
        self.assertEqual(done.seat, 1)
        await self.eventually(lambda: not bot.round_active)
        send_json(wire, op="whisper", name="Tet4Bot", text="!bot leave")
        await self.eventually(lambda: bot.room_id is None)
        self.assertFalse(running.done())

    async def test_team_item_round_filters_friendly_garbage_and_applies_enemy_item(self):
        captain, sidekick = await self.in_room("captain", "sidekick")
        bot = Bot(self.host, 1, "botaccount", "Tet4Bot", ["captain"], tls=False)
        bot.auto_start = False
        running = asyncio.create_task(bot.run("test-pass-2", register=True))
        self.addAsyncCleanup(self.stop, running)
        await self.eventually(lambda: 1 in bot.rooms and bot.whisper)
        captain.lobby.say("Chatting_HanChatStringToS", chat=dict(text=dict(message="!bot join 1")))
        await self.eventually(lambda: bot.seat == 2)
        captain.room.say("Room_OrderTypeTeamSetAutoTetris", seat=2, team=1)
        team = await captain.room.hear("Room_OrderTypeChangeTeamTetris")
        self.assertEqual((team.seat, team.team), (2, 1))
        captain.room.say("Room_AlterRoomToS", title="room", options="Y010MNN")   # as the client's
        await self.eventually(lambda: bot.room_options.startswith("Y01"))
        captain.room.say("Room_OrderTypeLetsGameStartTetris",
                         players=["captain", "sidekick", "Tet4Bot", "", "", ""],
                         teams=[2, 1, 1, 0, 0, 0])
        await self.eventually(lambda: bot.round_active and bot.item_round)
        self.assertIn(2, bot.players)
        sidekick.room.say("Room_OrderTypeGarbageSendTetris", seat=1, _1=3, _2=4, _3=2)
        await captain.room.hear("Room_OrderTypeGarbageSendTetris")
        captain.room.say("Room_OrderTypeItemUseTetris", seat=0, _1=2, _2=0, _4=1)
        applied = await captain.room.hear("Room_OrderTypeItemApplyTetris")
        risen = await captain.room.hear("Room_OrderTypeLineUpTetris")
        self.assertEqual((applied.seat, applied._1, risen._2, risen._4), (2, 0, 2, 2))
        self.assertEqual(sum(map(any, bot.board.rows)), 2)


    async def test_follow_moves_with_target_between_rooms(self):
        controller = await self.player("captain")
        bot = Bot(self.host, 1, "botaccount", "Tet4Bot", ["captain"], tls=False)
        running = asyncio.create_task(bot.run("test-pass-2", register=True))
        self.addAsyncCleanup(self.stop, running)
        await self.eventually(lambda: bot.whisper)
        room = await controller.create_room(options="N000MNN", limit=3)
        controller.lobby.say("Chatting_HanChatStringToS",
                             chat=dict(text=dict(message="!bot follow captain")))
        await self.eventually(lambda: bot.room_id == room and bot.seat is not None)
        controller.room.say("Room_ExitRoomToS", member="captain")
        await controller.room.hear("Room_DeleteMemberToC")
        next_room = await controller.create_room(options="N000MNN", limit=3)
        self.assertNotEqual(next_room, room)
        await self.eventually(lambda: bot.room_id == next_room and bot.seat is not None)
        self.assertEqual(bot.follow, "captain")

    async def test_adaptive_model_learns_between_rounds(self):
        controller = await self.player("captain")
        room = await controller.create_room(options="N000MNN", limit=2)
        bot = Bot(self.host, 1, "botaccount", "Tet4Bot", ["captain"], tls=False, speed=120, seed=0)
        bot.auto_start = False
        running = asyncio.create_task(bot.run("test-pass-2", register=True))
        self.addAsyncCleanup(self.stop, running)
        await self.eventually(lambda: room in bot.rooms and bot.whisper)
        controller.lobby.say("Chatting_HanChatStringToS", chat=dict(text=dict(message="!bot status")))
        line = None
        while not line or line.member != "Tet4Bot":
            line = (await controller.lobby.hear("Chatting_HanChatStringToC")).chat
        self.assertIn("adaptive", line.text.message)
        await asyncio.sleep(.55)
        controller.lobby.say("Chatting_HanChatStringToS", chat=dict(text=dict(message=f"!bot join {room}")))
        await self.eventually(lambda: bot.room_id == room and bot.seat == 1)
        async def start():
            controller.room.say("Room_OrderTypeLetsGameStartTetris",
                                players=["captain", "Tet4Bot", "", "", "", ""], teams=[0] * 6)
            await controller.room.hear(START)
            await self.eventually(lambda: bot.round_active)

        await start()
        first_pace, power = bot.adaptive_target(time.monotonic())
        board = Board()
        piece = board.landing(Placement(1))
        controller.room.say("Room_OrderTypePolyMinoPutTetris", seat=0, **piece.wire())
        await self.eventually(lambda: len(bot.adaptation.samples[0].placed) == 1)
        async with asyncio.timeout(7):
            while (answer := await controller.room.hear("Room_OrderTypePolyMinoPutTetris")).seat != 1:
                pass
        bag = Bag(0)
        expected, _ = model.plan(board, Placement(bag.next()), power=power, upcoming=bag.next(),
                                 players=2)
        for field, value in expected.wire().items():
            self.assertEqual(getattr(answer, field), value)
        after, _ = board.lock(piece)
        second = after.landing(Placement(2))
        controller.room.say("Room_OrderTypePolyMinoPutTetris", seat=0, **second.wire())
        await self.eventually(lambda: len(bot.adaptation.samples[0].placed) == 2)
        await controller.die()
        await self.eventually(lambda: not bot.round_active)
        self.assertEqual(bot.adaptation.memory["captain"].rounds, 1)
        expected = Bag(bot.random.state)
        await start()
        await self.eventually(lambda: len(bot.preview) == 9)
        self.assertEqual([bot.falling.piece.kind, bot.upcoming, *bot.preview],
                         [expected.next() for _ in range(11)])
        self.assertLess(bot.adaptive_target(time.monotonic())[0], first_pace)

    async def test_bot_can_host_a_round_with_a_confirmed_shared_bag(self):
        controller = await self.player("captain")
        controller.room_capability = SHARED_BAG
        bot = Bot(self.host, 1, "botaccount", "Tet4Bot", ["captain"], tls=False)
        running = asyncio.create_task(bot.run("test-pass-2", register=True))
        self.addAsyncCleanup(self.stop, running)
        await self.eventually(lambda: bot.whisper)
        controller.lobby.say("Chatting_HanChatStringToS", chat=dict(text=dict(message="!bot create")))
        await self.eventually(lambda: bot.room_id is not None and bot.seat == 0)
        await controller.join_room(bot.room_id)
        reply = await controller.room.hear(START)
        self.assertEqual(reply.players[:2], ["Tet4Bot", "captain"])
        self.assertEqual(reply.map, "노맵")
        seed = confirmed_piece_seed(reply.cells)
        self.assertIsNotNone(seed)
        await self.eventually(lambda: len(bot.preview) == 9)
        expected = Bag(seed)
        self.assertEqual([bot.falling.piece.kind, bot.upcoming, *bot.preview],
                         [expected.next() for _ in range(11)])

    async def test_host_auto_starts_when_any_second_player_is_ready(self):
        controller = await self.player("captain")
        guest = await self.player("guest")
        bot = Bot(self.host, 1, "botaccount", "Tet4Bot", ["captain"], tls=False)
        running = asyncio.create_task(bot.run("test-pass-2", register=True))
        self.addAsyncCleanup(self.stop, running)
        await self.eventually(lambda: bot.whisper)
        controller.lobby.say("Chatting_HanChatStringToS",
                             chat=dict(text=dict(message="!bot create")))
        await self.eventually(lambda: bot.room_id is not None and bot.seat == 0)
        async with asyncio.timeout(3):
            while (await controller.lobby.hear("Chatting_HanChatStringToC")).chat.text.message != f"I joined room {bot.room_id}.":
                pass
        await guest.join_room(bot.room_id)
        started = await guest.room.hear(START)
        self.assertEqual(started.players[:2], ["Tet4Bot", "guest"])

    async def test_invitation_makes_the_bot_join_without_a_command(self):
        controller = await self.player("captain")
        room = await controller.create_room(options="N000MNN", limit=3)
        bot = Bot(self.host, 1, "botaccount", "Tet4Bot", ["captain"], tls=False)
        running = asyncio.create_task(bot.run("test-pass-2", register=True))
        self.addAsyncCleanup(self.stop, running)
        await self.eventually(lambda: "Tet4Bot" in bot.online_members and bot.whisper)
        controller.lobby.say("Channel_InviteGameToMemberToS", room=room, message="join",
                             target="Tet4Bot")
        await self.eventually(lambda: bot.room_id == room and bot.seat == 1)

    async def test_unrestricted_bot_locks_to_first_valid_command_and_releases(self):
        alice = await self.player("alice")
        bob = await self.player("bobby")
        bot = Bot(self.host, 1, "botaccount", "Tet4Bot", tls=False)
        running = asyncio.create_task(bot.run("test-pass-2", register=True))
        self.addAsyncCleanup(self.stop, running)
        await self.eventually(lambda: "bobby" in bot.online_members)

        async def send(player, message, reply_start):
            player.lobby.say("Chatting_HanChatStringToS", chat=dict(text=dict(message=message)))
            async with asyncio.timeout(3):
                while True:
                    line = (await player.lobby.hear("Chatting_HanChatStringToC")).chat
                    if line.member == "Tet4Bot" and line.text.message.startswith(reply_start):
                        return

        await send(alice, "!bot status", "Tet4 Bot:")
        self.assertIsNone(bot.controller)
        await asyncio.sleep(.55)
        await send(alice, "!bot speed absurd", "Set a speed")
        self.assertIsNone(bot.controller)
        await send(bob, "!bot speed 80", "bobby now controls")
        await send(alice, "!bot speed 30", "bobby currently controls")
        self.assertEqual((bot.controller, bot.ppm), ("bobby", 80))
        await asyncio.sleep(.55)
        await send(bob, "!bot release", "Control released")
        self.assertIsNone(bot.controller)
        await send(alice, "!bot create", "alice now controls")
        await self.eventually(lambda: bot.room_id and bot.seat == 0)
        alice.lobby.close()
        await self.eventually(lambda: bot.controller is None)
        self.assertIsNotNone(bot.room_id)
        await asyncio.sleep(.55)
        await send(bob, "!bot speed 70", "bobby now controls")
        self.assertEqual((bot.controller, bot.ppm), ("bobby", 70))

    async def ticket(self, account):
        _, writer, reply = await json_request(self.host, False, op="login", name=account,
                                               password="test-pass-1")
        writer.close()
        return reply["ticket"]

    @staticmethod
    async def stop(task):
        task.cancel()
        results = await asyncio.gather(task, return_exceptions=True)
        if not isinstance(results[0], asyncio.CancelledError):
            raise results[0] or AssertionError("Bot stopped early")
