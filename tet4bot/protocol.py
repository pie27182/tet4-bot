"""Use the server's own codec and transport for normal protocol interoperability."""

import asyncio
import json
import secrets

from tet4server.client.cipher import SHARE, streams
from tet4server.client.codec import LAYOUTS, MESSAGES, U32, Message, pack
from tet4server.client.connection import EMPTY_SLOT, Connection, read_frame

TIMEOUT = 8
SHARED_BAG = "tet4-bag-v1"


def offer_piece_seed():
    return list(b"T4Q?" + secrets.token_bytes(4))


def confirmed_piece_seed(cells):
    if len(cells) != 8 or bytes(cells[:4]) != b"T4Q!":
        return None
    return int.from_bytes(bytes(cells[4:]), "little")


class Failure(Exception):
    """An operation the server or bot refused."""


async def require(awaitable):
    return await asyncio.wait_for(awaitable, TIMEOUT)


class Wire(Connection):
    @classmethod
    async def open(cls, host, port):
        wire = cls(*await require(asyncio.open_connection(host, port)))
        try:
            share = secrets.token_bytes(SHARE)
            wire.writer.write(share)
            reply = await require(wire.reader.readexactly(SHARE))
            wire.sent, wire.received = streams(share, reply)
        except BaseException:
            wire.close()
            raise
        return wire

    def say(self, name, **fields):
        self.send(pack(name, **fields))

    async def events(self):
        while batch := await self.receive():
            layer, body = batch
            while body and layer < 4:
                end = 4
                if body[:4] != EMPTY_SLOT:
                    layout = MESSAGES.get((layer, body[:4]))
                    if layout is None:
                        break
                    fields, end = layout.unpack(body, 4)
                    yield layout.name, fields
                body, layer = body[end:], layer + 1

    async def ask(self, events, answer, name, **fields):
        self.say(name, **fields)

        async def receive():
            async for event, body in events:
                if event == answer:
                    return body
            raise Failure(f"The connection closed before {answer}.")
        return await require(receive())


def check(reply):
    if getattr(reply, "result", "") or getattr(reply, "login_result", 0):
        raise Failure(getattr(reply, "error", "") or "The server refused the request.")


def send_json(writer, **request):
    writer.write(json.dumps(request).encode() + b"\n")


async def json_request(host, tls, **request):
    reader, writer = await require(asyncio.open_connection(host, 10455, ssl=tls))
    try:
        send_json(writer, **request)
        reply = json.loads(await require(reader.readline()))
        if not reply["ok"]:
            raise Failure(reply["error"])
        return reader, writer, reply
    except BaseException:
        writer.close()
        raise


async def directory(host, number):
    reader, writer = await require(asyncio.open_connection(host, 15000))
    try:
        body = pack("CDS_ReqSelect", transaction=1, table="Channel").body
        writer.write(U32.pack(len(body)) + body)
        reply = Message(None, await require(read_frame(reader)))
        if reply.name != "CDS_AnsSelect" or reply.fields().error:
            raise Failure("The directory did not return a channel list.")
        for game, arena, channel, address, port, *_ in reply.fields().rows:
            if game == "TET4" and channel.endswith(f"{number:03}"):
                return arena, channel, address or host, int(port)
        raise Failure(f"Channel {number} was not advertised.")
    finally:
        writer.close()


def board_recipient(seat, combo):
    """The desktop writes the target in f5 and combo in f13 (0x430470).

    The server's older table calls f13 "to". Keep its codec and put the values in their
    physical slots without changing the table on the server.
    """
    fields = LAYOUTS["Room_OrderTypeBasicDataTetris"].fields
    combo = min(combo, 255)
    return dict(to=seat, _13=combo) if "_13" in fields else dict(_5=seat, to=combo)
