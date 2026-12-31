"""Command-line entry point."""

import argparse
import asyncio
import getpass
import ipaddress
import logging
import os

from .bot import Bot, MODES
from .protocol import Failure
from .tbp import find_engine


def main():
    parser = argparse.ArgumentParser(prog="tet4bot", description="Run an openly identified Tet4 bot.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--channel", type=int, default=1, choices=range(1, 1000), metavar="N")
    parser.add_argument("--account", required=True)
    parser.add_argument("--nick", default="Tet4Bot", help="nickname when setting up a new account")
    parser.add_argument("--controller", action="append", default=[], metavar="NICK",
                        help="restrict chat control to this nickname (repeatable)")
    parser.add_argument("--mode", choices=MODES, default="model",
                        help="model (default: adaptive DQN + Cold Clear) or classic search")
    parser.add_argument("--engine", metavar="PATH",
                        help="Cold Clear TBP executable (default: auto-detect cc-tbp)")
    parser.add_argument("--speed", type=int, choices=range(10, 121), default=120, metavar="PPM")
    parser.add_argument("--seed", type=int, help="override the local game seed for a replay")
    parser.add_argument("--register", action="store_true")
    parser.add_argument("--local-plaintext", action="store_true", help="only for a loopback test server")
    args = parser.parse_args()
    if args.local_plaintext:
        try:
            loopback = args.host == "localhost" or ipaddress.ip_address(args.host).is_loopback
        except ValueError:
            loopback = False
        if not loopback:
            parser.error("--local-plaintext requires a loopback address")
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    password = os.environ.get("TET4_BOT_PASSWORD") or getpass.getpass("Tet4 account password: ")
    bot = Bot(args.host, args.channel, args.account, args.nick, args.controller,
              tls=False if args.local_plaintext else True, seed=args.seed,
              speed=args.speed, mode=args.mode, engine=find_engine(args.engine))
    try:
        asyncio.run(bot.run(password, register=args.register))
    except KeyboardInterrupt:
        return
    except (Failure, OSError, EOFError, ValueError) as error:
        parser.exit(1, f"tet4-bot: {error}\n")


if __name__ == "__main__":
    main()
