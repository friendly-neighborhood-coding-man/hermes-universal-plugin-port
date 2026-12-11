"""UVP Deeper isolation probe. Runs inside the sandbox before any fixture is launched.

Argument 1: one JSON object from the runner with the mock host, port and nonce, the sandbox network's
gateway address, and the exact targets to try. It reports, per target, what it observed: whether the mock
answered with that nonce; whether a TCP connection to each public address could be opened; whether each
public name and each Docker host-gateway name resolved; and whether a TCP connection to each listed port
of the gateway address could be opened. It prints one JSON object and draws no conclusion beyond these
targets. It sends no data to any public destination: a TCP attempt only opens (and immediately closes)
a connection if one is possible at all.
"""
import json
import socket
import sys

TIMEOUT = 3.0


def tcp(host, port):
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(TIMEOUT)
    try:
        s.connect((host, port))
        return True, None, None
    except OSError as e:
        return False, f"{type(e).__name__}: {e}", e.errno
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
    spec = json.loads(sys.argv[1])
    reachable, nonce_ok, err = mock_check(spec["host"], int(spec["port"]), spec["nonce"])
    out = {"mock_reachable": reachable, "mock_nonce_ok": nonce_ok, "mock_error": err,
           "tcp": [], "dns": [], "host_gateway": [], "gateway": None}
    for h, p in spec["tcp"]:
        ok, e, no = tcp(h, int(p))
        out["tcp"].append({"target": f"{h}:{p}", "connected": ok, "error": e, "errno": no})
    for n in spec["dns"]:
        addrs, e = resolve(n)
        out["dns"].append({"name": n, "resolved": bool(addrs), "error": e})
    for n in spec["host_gateway"]:
        addrs, e = resolve(n)
        connected = any(tcp(a, 80)[0] for a in addrs[:2])
        out["host_gateway"].append({"name": n, "resolved": bool(addrs), "connected": connected, "error": e})
    gw = spec.get("gateway")
    if gw:
        ports = []
        for p in spec["gateway_ports"]:
            ok, e, no = tcp(gw, int(p))
            ports.append({"port": int(p), "connected": ok, "error": e, "errno": no})
        out["gateway"] = {"address": gw, "ports": ports}
    print(json.dumps(out, sort_keys=True))


if __name__ == "__main__":
    main()
