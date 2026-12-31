# tet4-bot

A headless Python player for [tet4-server](https://github.com/pie27182/tet4-server).
It joins through the normal account, channel and room connections. Use a separate bot
account and a visible bot nickname. The game loop needs only Python and a server checkout.

## Run

Use Python 3.11 or newer. From a directory that will contain both checkouts:

```sh
git clone https://github.com/pie27182/tet4-server.git
git clone https://github.com/pie27182/tet4-bot.git
export PYTHONPATH="$PWD/tet4-server${PYTHONPATH:+:$PYTHONPATH}"
cd tet4-bot
python3 -m tet4bot --host YOUR_SERVER --account tet4bot --nick Tet4Bot --register
```

The account password is prompted securely, or read from `TET4_BOT_PASSWORD` for service
deployments. Use `--register` once for a fresh account and omit it on subsequent starts.
The account service uses verified TLS by default. For a test server bound to a loopback
address and started without TLS, use `--host 127.0.0.1 --local-plaintext`. The process
uses the directory on 15000, the advertised channel/game ports, and the account and
whisper service on 10455. One process stays on one channel, selected with `--channel`.

The defaults are the strong adaptive model: `--mode model`, `--speed 120`, and a Cold Clear
TBP engine found automatically from `--engine`, `TET4_BOT_ENGINE`, `cc-tbp` on `PATH`, or a
sibling `cold-clear/target/release/cc-tbp` checkout. With no engine binary the bundled DQN
still runs in the same adaptive mode. `--controller` restricts commands to exact nicknames.

## Chat

Type `/w Tet4Bot play` in the lobby or room chat to whisper the command to the bot.
In a direct message window, type just `play`. For a public command, type `!bot play`
or address the bot by nickname with `!Tet4Bot play`.

By default, the first player on the same channel to give an accepted control command
gets exclusive control. `play` claims control and creates the room; the host bot starts
automatically once two ready players are present and keeps starting rounds after each
result. Use `claim` to reserve control. Help, status and invalid commands leave ownership
alone. Use `release` to hand control back. Leaving the channel also releases control and
cancels queued movement. The current round and automatic room hosting continue.

Pass `--controller YourNickname` at startup for a fixed list of allowed nicknames.
Repeat the flag for additional controllers.

| Command | Action |
| --- | --- |
| `play` | Create a room that auto-starts and replays when two players are ready |
| `claim` | Take control when no one controls the bot |
| `release` | Give up control in first-player mode |
| `join 12` | Move to room 12 as soon as it is available and the current round ends |
| `follow Alice` | Follow the online player Alice (exact nickname) into eligible rooms on this channel |
| `stop` | Stop following or cancel a queued move |
| `leave` | Return to the lobby after the current round |
| `create` | Create and enter a public No Item room from the lobby |
| `create items` | Create a public Item room (No Item keeps Cold Clear enabled) |
| `start` | Start a round immediately when the bot is host and at least two players are ready |
| `team 1` | Pick team 1–3, or 0 for free-for-all, while waiting |
| `mode model` | Use the default learned + Cold Clear adaptive policy (switch back between rounds) |
| `mode classic` | Switch back to the original search and fixed pace between rounds |
| `speed 80` | Set the pace limit for model/classic play, 10–120 pieces per minute (default 120) |
| `status` | Show room, mode, pace and follow target |
| `help` | Show the command list |

The bot replies with the room number after entering. As room host it starts automatically
as soon as two ready players are present, then starts every next round automatically after
the result; `start` is only an optional manual trigger. An invitation from an allowed
controller makes a lobby bot join that room without another command. Players can also just
join the bot's room and play: no `auto` qualifier or start command is needed.

The bot can join public Item and No Item rooms with up to six players, in free-for-all
or teams, on No Map. It ignores regular garbage from teammates. Race, Survival,
Painting, named maps and password rooms are outside this implementation. A room switch
waits until the round ends. The `follow` and `status` replies say when the bot is waiting
or why it cannot enter.

Item rooms use the desktop combo roll and marked cells, with six inventory slots. The bot
handles incoming timed and field effects and can claim and use items from cleared rows.
It accepts a field swap sent by another player and discards a field-swap item it collects.
Reflecting field swaps and emblem-extended inventories are unsupported.

## How it plays

The bot has a seeded seven-piece bag and searches legal moves and rotations. Both modes
execute moves through gravity, contact delay, rotation and collision checks. The pace
caps deliberate hard drops. Pieces can still lock from gravity.

**Classic** is available with `--mode classic` or the `mode classic` command. It penalizes
holes, stack height and steep edges, and rewards line clears.

**Model is the default.** With a Cold Clear binary present it sends the board, Hold state,
current piece and the full ten-piece preview, and uses the returned move including Tet4
Hold swaps; every move is still verified as a reachable Tet4 path and played through normal
gravity, kicks and inputs. Without an external engine it ranks reachable placements with the
bundled pretrained Tetris DQN (cleared lines, holes, adjacent height differences and total
height after clearing). The weights stay fixed and run on the CPU in standard Python.

Model mode also adapts to opponents. It estimates strength from placed pieces and outgoing
garbage over the last 15 seconds, after at least five seconds and two placements. When the
controller is out, it uses the strongest estimated active opponent. At lower strength it
favors simpler moves; at higher strength it favors attacks, including reachable T-spins and
one preview lookahead. Completed, counted rounds update each opponent's estimate and target
for the next round: losing raises the target, winning lowers it. Estimates for up to 128
nicknames live for the running process and reset on restart. The hard-drop target ranges
from 10 to 120 pieces per minute, capped by `--speed` or `speed`.

Wire fields and room flow come from the server's message table and the desktop client.
The client reports its own placements, clears, garbage and measured statistics through
normal room messages. T-spins use the desktop's kick and corner checks and the corresponding
collapse and garbage values. The bot supports Tet4 Hold and T-spin placements; Cold Clear
does not ship a fixed Perfect Clear opener book, so it chooses openers by search/adaptation.
Classic search is deterministic for the same board, bag seed and difficulty.
In multiplayer, the arrival time of an opponent's attack affects the board and available moves.

### Optional stronger engine

The bundled DQN runs without another program. For the strongest default play, build the
separately licensed [Cold Clear](https://github.com/MinusKelvin/cold-clear) TBP binary with
`cargo build --release -p cc-tbp` in the upstream checkout. The bot discovers a sibling
`cold-clear/target/release/cc-tbp`, `cc-tbp` on `PATH`, or `TET4_BOT_ENGINE` automatically;
`--engine /path/to/cc-tbp` overrides it. The engine is used in model mode for No Item rooms
with full Hold and ten-piece preview. An unavailable, slow or incompatible suggestion falls
back to the bundled policy. Every suggestion must match a reachable Tet4 placement and is
played through the same controls. Cold Clear is MPL-2.0 and is installed separately.

### How the desktop gets its pieces

In the supplied Tet4 1.3.4 decompilation, `CHGTetApp::DialogRun` (0x4d0c50) seeds the local
CRT RNG from `_time64`. The two matrix queue paths (0x57be10 and 0x56ea60) call
`FUN_004e7840`, which selects and removes `rand() % remaining` from the local bag.
`Room_OrderTypeLetsGameStartOkTetris` (0x4586b0) supplies map data and participants.
`Room_OrderTypePolyMinoPutTetris` (0x4589a0) describes a placement that has already happened.
The protocol tables in the archive and the companion DLLs expose no way to supply that
bag with a seed or a sequence over the network. The web seed function in `HgCom3.dll` is
for web encoding. The RNG calls in `HgModel3.dll` include lobby facilities such as random
room names.

The bot uses the same local CRT draw algorithm and ten-piece prefill. The process start time
seeds it by default. Each round discards the old bag without reseeding the CRT (0x57d020).
`--seed` reproduces the bot's own random stream under the same draw history. The desktop
also spends values on local operations such as game music and item selection, so equal
process seeds alone cannot synchronize matches.

On a server with [shared piece seeds](https://github.com/pie27182/tet4-server/blob/main/docs/PROTOCOL.md#shared-piece-seed-for-capable-clients),
mapless Item and No Item rounds share the base queue when every participant supports it.
The host sends the proposal and only the server's confirmed seed starts the shared bag.
The bot keeps gameplay effects on its local RNG. A legacy desktop participant keeps the
round on the original local randomizer.

## Related open-source work

| Project | License | Relevance |
| --- | --- | --- |
| [allenfrostline/Tetris-AI](https://github.com/allenfrostline/Tetris-AI) | [MIT](https://github.com/allenfrostline/Tetris-AI/blob/master/LICENSE) | A small Python heuristic player with a public commit history from 2017 |
| [Cold Clear](https://github.com/MinusKelvin/cold-clear) | [MPL-2.0](https://github.com/MinusKelvin/cold-clear/blob/master/LICENSE) | A competitive Rust search bot, started in 2019 |
| [solution-finder](https://github.com/knewjade/solution-finder) | [MIT](https://github.com/knewjade/solution-finder/blob/main/LICENSE) | A Java solver for specific positions, started in 2017 |
| [nuno-faria/tetris-ai](https://github.com/nuno-faria/tetris-ai) | [MIT](https://github.com/nuno-faria/tetris-ai/blob/master/LICENSE) | A Python reinforcement-learning project, started in 2019 |

The creation dates point to public work before widely available generative coding assistants.
They do not certify every later commit.

Model mode bundles the dense weights from the MIT-licensed
[`sample.keras`](https://github.com/nuno-faria/tetris-ai/blob/b7aef86fca9a04425dd0cffe14eceee18811563e/sample.keras).
The weights are exported without the training state. Each neuron's input weights followed by
its bias are stored as little-endian float32 values, for layers 4 → 32 → 32 → 32 → 1.
The original license is in [`tet4bot/tetris-dqn.LICENSE`](tet4bot/tetris-dqn.LICENSE).

The MIT-licensed [Tetris RL Web](https://github.com/art-ps/tetris-rl-web) also runs a
pretrained DQN on the CPU, using a larger exported model. The
[AI-Adaptive Tetris demo](https://github.com/Simba-Amatya/Adaptive_Difficulty_in_Tetris_Using_Machine-Learning)
estimates skill from local input and board telemetry to adjust its single-player rules.

## Verify

```sh
python3 -m unittest discover -s tests -v
```

The integration test starts an isolated server through its test harness. It exercises
lobby and room chat, whispers, room following, piece placement, incoming garbage and
a real round result. The application imports the codec and transport from the server
checkout without vendoring either.
