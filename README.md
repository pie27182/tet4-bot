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

## Chat

Type `/w Tet4Bot play` in the lobby or room chat to whisper the command to the bot.
In a direct message window, type just `play`. For a public command, type `!bot play`
or address the bot by nickname with `!Tet4Bot play`.

By default, the first player on the same channel to give an accepted control command
gets exclusive control. `play` claims control, creates the room and starts the first
round when you join. Use `claim` to reserve control. Help, status and invalid commands
leave ownership alone. Use `release` to hand control back. Leaving the channel also
releases control and cancels queued movement and automatic start. The current round
continues.

Pass `--controller YourNickname` at startup for a fixed list of allowed nicknames.
Repeat the flag for additional controllers.

| Command | Action |
| --- | --- |
| `play` | Create a room and start the first round when you join |
| `claim` | Take control when no one controls the bot |
| `release` | Give up control in first-player mode |
| `join 12` | Move to room 12 as soon as it is available and the current round ends |
| `follow Alice` | Follow the online player Alice (exact nickname) into eligible rooms on this channel |
| `stop` | Stop following or cancel a queued move |
| `leave` | Return to the lobby after the current round |
| `create` | Create and enter a public No Item room from the lobby |
| `create auto` | Create and enter a room, then start the first round when the controller who sent the command joins |
| `start` | Start a round when the bot is host and at least two players are ready |
| `mode model` | Switch to the learned placement policy and adaptive pace between rounds |
| `mode classic` | Switch back to the original search and fixed pace between rounds |
| `level easy` | Choose the classic search level and its default pace |
| `speed 40` | Set the intentional hard-drop pace or model pace limit to 10–120 pieces per minute |
| `status` | Show room, difficulty, pace and follow target |
| `help` | Show the command list |

The bot replies with the room number after entering. With `create auto`, other players
can join but only the requesting controller triggers the first round. `stop`
cancels that automatic start and `start` starts later rounds.

The supported format is public No Item, free-for-all, with no map and no password.
A room switch waits until the server ends the round. The bot answers in the chat that
received the command. `follow` joins only rooms in that supported format: while the player
is in the lobby, in an Item room, in a private or full room, or in a round already under
way, the bot stays where it is until the player's room becomes eligible. The `follow` and
`status` replies say when the bot is waiting or why it cannot enter.

## How it plays

The bot has a seeded seven-piece bag and searches legal moves and rotations. Both modes
execute moves through gravity, contact delay, rotation and collision checks. The pace
caps deliberate hard drops. Pieces can still lock from gravity.

**Classic** is the default. It penalizes holes, stack height and steep edges, and rewards
line clears. Easy and normal evaluate the current piece. Hard considers one visible preview.

**Model** ranks reachable placements with a pretrained Tetris DQN. Start with `--mode model`
or whisper `/w Tet4Bot mode model` between rounds. The model uses cleared lines, holes,
adjacent height differences and total height after clearing. The included 9,220-byte weights
run on the CPU in standard Python.

Model mode adjusts both pace and placement priorities. It estimates the controlling player's
strength from placed pieces and outgoing garbage over the last 15 seconds, after at least
five seconds and two placements. When the controller is out, it uses the strongest estimated
active opponent. At lower strength it favors simpler moves; at higher strength it favors
attacks, including reachable T-spins, and searches three candidates one visible piece ahead.

Completed, counted rounds update each opponent's estimate and the bot's target for the next
round. Losing raises the target, winning lowers it. The bot remembers estimates for up to 128
nicknames in the running process. This history resets on restart. The weights stay fixed.
The deliberate hard-drop target ranges from 10 to 120 pieces per minute, or up to the
limit from `--speed` or the `speed` command.

Wire fields and room flow come from the server's message table and the desktop client.
The client reports its own placements, clears, garbage and measured statistics through
normal room messages. T-spins use the desktop's kick and corner checks and the corresponding
collapse and garbage values. The bot plays without Hold or an opening book.
Classic search is deterministic for the same board, bag seed and difficulty.
In multiplayer, the arrival time of an opponent's attack affects the board and available moves.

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
