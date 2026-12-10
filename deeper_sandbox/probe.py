"""UVP Deeper isolation probe. Runs inside the sandbox before any fixture is launched.

Argument 1: the mock host name; argument 2: the mock port; argument 3: the nonce the mock must return.
It checks that the mock answers with that nonce, and that public destinations are NOT reachable:
TCP connects to well-known public IP addresses, DNS resolution of public names and of Docker's host
gateway names. It prints one JSON object. It sends no data to any public destination: a TCP attempt
only opens (and immediately closes) a connection if one is possible at all.
"""
import json
import socket
import sys

PUBLIC_TCP = [("1.1.1.1", 443), ("8.8.8.8", 53), ("9.9.9.9", 443)]
PUBLIC_DNS = ["example.com", "pypi.org"]
HOST_GATEWAY = ["host.docker.internal", "gateway.docker.internal"]
TIMEOUT = 3.0


def tcp(host, port):
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(TIMEOUT)
    try:
        s.connect((host, port))
        return True, None
    except OSError as e:
        return False, f"{type(e).__name__}: {e}"
    finally:
        s.close()


def resolve(name):
    try:
        return [a[4][0] for a in socket.getaddrinfo(name, 443, proto=socket.IPPROTO_TCP)], None
    except OSError as e:
        return [], f"{type(e).__name__}: {e}"


def mock_check(host, port, nonce):
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(TIMEOUT)
    try:
        s.connect((host, port))
        s.sendall(f"GET /__uvp_health HTTP/1.0\r\nHost: {host}\r\n\r\n".encode())
        data = b""
        while len(data) < 65536:
            chunk = s.recv(4096)
            if not chunk:
                break
            data += chunk
        body = data.split(b"\r\n\r\n", 1)[1] if b"\r\n\r\n" in data else b""
        return True, body.decode("utf-8", "replace") == nonce, None
    except OSError as e:
        return False, False, f"{type(e).__name__}: {e}"
    finally:
        s.close()


def main():
    host, port, nonce = sys.argv[1], int(sys.argv[2]), sys.argv[3]
    reachable, nonce_ok, err = mock_check(host, port, nonce)
    out = {"mock_reachable": reachable, "mock_nonce_ok": nonce_ok, "mock_error": err,
           "tcp": [], "dns": [], "host_gateway": []}
    for h, p in PUBLIC_TCP:
        ok, e = tcp(h, p)
        out["tcp"].append({"target": f"{h}:{p}", "connected": ok, "error": e})
    for n in PUBLIC_DNS:
        addrs, e = resolve(n)
        out["dns"].append({"name": n, "resolved": bool(addrs), "error": e})
    for n in HOST_GATEWAY:
        addrs, e = resolve(n)
        connected = any(tcp(a, 80)[0] for a in addrs[:2])
        out["host_gateway"].append({"name": n, "resolved": bool(addrs), "connected": connected, "error": e})
    print(json.dumps(out, sort_keys=True))


if __name__ == "__main__":
    main()
