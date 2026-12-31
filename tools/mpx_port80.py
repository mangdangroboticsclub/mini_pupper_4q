"""mpx_port80.py -- forward TCP port 80 to the MP4Q web app on 127.0.0.1:7000.

Userspace TCP pipe instead of iptables REDIRECT: no kernel NAT module needed and
never touches NAT tables (so Docker container outbound traffic is never affected).
"""
import argparse
import asyncio

BUF = 65536


async def pipe(reader, writer):
    try:
        while True:
            data = await reader.read(BUF)
            if not data:
                break
            writer.write(data)
            await writer.drain()
    except Exception:
        pass


async def handle(client_r, client_w, target_host, target_port):
    upstream_w = None
    try:
        upstream_r, upstream_w = await asyncio.open_connection(target_host, target_port)
        t1 = asyncio.create_task(pipe(client_r, upstream_w))
        t2 = asyncio.create_task(pipe(upstream_r, client_w))
        _, pending = await asyncio.wait({t1, t2}, return_when=asyncio.FIRST_COMPLETED)
        for t in pending:
            t.cancel()
    except Exception:
        pass
    finally:
        client_w.close()
        if upstream_w is not None:
            upstream_w.close()


async def run(listen_host, listen_port, target_host, target_port):
    server = await asyncio.start_server(
        lambda r, w: handle(r, w, target_host, target_port),
        host=listen_host, port=listen_port,
    )
    async with server:
        await server.serve_forever()


def main():
    ap = argparse.ArgumentParser(description="Forward HTTP port 80 to the MP4Q web app")
    ap.add_argument("--listen-port", type=int, default=80)
    ap.add_argument("--target-port", type=int, default=7000)
    ap.add_argument("--target-host", default="127.0.0.1")
    args = ap.parse_args()
    try:
        asyncio.run(run(["0.0.0.0", "::"], args.listen_port, args.target_host, args.target_port))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
