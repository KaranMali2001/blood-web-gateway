#!/usr/bin/env python3
"""Checks that Blood's TLS refuses bad certificates, against local servers only. Use: check.py TLS_CHECK_BINARY"""
import http.server, re, socket, ssl, subprocess, sys, tempfile, threading, time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

def openssl(*args):
    done = subprocess.run(["openssl", *map(str, args)], capture_output=True, text=True)
    if done.returncode:
        raise SystemExit(f"openssl {args[0]} failed: {done.stderr}")


def new_key(path):
    openssl("genpkey", "-algorithm", "EC", "-pkeyopt", "ec_paramgen_curve:P-256", "-out", path)


def make_ca(tmp, name):
    new_key(tmp / f"{name}.key")
    openssl("req", "-x509", "-new", "-key", tmp / f"{name}.key", "-subj", f"/CN=Test {name}", "-days", 2,
            "-addext", "keyUsage=critical,keyCertSign,cRLSign", "-out", tmp / f"{name}.pem")


def make_leaf(tmp, name, ca, san="localhost", dates=("-days", "2")):
    new_key(tmp / f"{name}.key")
    openssl("req", "-new", "-key", tmp / f"{name}.key", "-subj", f"/CN={san}", "-out", tmp / f"{name}.csr")
    (tmp / f"{name}.ext").write_text(
        "basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\n"
        f"extendedKeyUsage=serverAuth\nsubjectAltName=DNS:{san}\n")
    signer = ["-CA", tmp / f"{ca}.pem", "-CAkey", tmp / f"{ca}.key"] if ca else ["-key", tmp / f"{name}.key"]
    openssl("x509", "-req", "-in", tmp / f"{name}.csr", *signer, *dates,
            "-extfile", tmp / f"{name}.ext", "-out", tmp / f"{name}.pem")


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def setup(self):
        self.request.settimeout(10)
        self.request = self.server.context.wrap_socket(self.request, server_side=True)
        self.server.versions.add(self.request.version())
        super().setup()

    def do_GET(self):
        self.server.requests.append((self.client_address[1], self.path))
        if self.path == "/slow":
            self.server.stop.wait(8)
        self.send_response(200)
        if self.path == "/trickle":
            self.send_header("Content-Length", "1000")
            self.end_headers()
            for _ in range(80):
                self.wfile.write(b"x")
                self.wfile.flush()
                if self.server.stop.wait(0.1):
                    return
            return
        body = b"y" * (5000 if self.path == "/big" else 2)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_):
        pass


class Server(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, cert, key):
        super().__init__(("127.0.0.1", 0), Handler)
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.context.minimum_version = ssl.TLSVersion.TLSv1_3
        self.context.load_cert_chain(cert, key)
        self.versions, self.requests, self.accepted, self.errors = set(), [], [], []
        self.stop = threading.Event()
        threading.Thread(target=self.serve_forever, daemon=True).start()

    def get_request(self):
        pair = super().get_request()
        self.accepted.append(pair[1][1])
        return pair

    def handle_error(self, *_):
        self.errors.append(str(sys.exc_info()[1]))

    @property
    def port(self):
        return self.server_address[1]


def run(binary, *args):
    done = subprocess.run([binary, *map(str, args)], capture_output=True, text=True, timeout=45)
    return done.returncode, done.stdout + done.stderr


def check_local(binary, tmp):
    make_ca(tmp, "ca")
    make_ca(tmp, "other_ca")
    make_leaf(tmp, "good", "ca")
    make_leaf(tmp, "expired", "ca", dates=("-not_before", "20250101000000Z", "-not_after", "20250201000000Z"))
    make_leaf(tmp, "wrong_host", "ca", san="wrong.test")
    make_leaf(tmp, "self_signed", None)
    make_leaf(tmp, "unknown_issuer", "other_ca")
    ca = tmp / "ca.pem"

    def serve(name):
        return Server(tmp / f"{name}.pem", tmp / f"{name}.key")

    def control():
        server = serve("good")
        code, out = run(binary, ca, f"https://localhost:{server.port}/", 1, 10000, 4096)
        ok = code == 0 and " status 200" in out and server.versions == {"TLSv1.3"} and len(server.requests) == 1
        return ok, "control: good certificate connects", f"{out.strip()} | server: {server.versions}"

    def refused(name, cert, kind, fault, roots=ca):
        server = serve(cert)
        code, out = run(binary, roots, f"https://localhost:{server.port}/", 1, 10000, 4096)
        time.sleep(0.3)
        ok = code == 0 and f" tls TlsErrorKind.{kind} Error.Cert {{ fault: CertError.{fault}," in out
        ok = ok and " status " not in out
        ok = ok and len(server.accepted) >= 1 and not server.requests
        return ok, f"refused: {name}", f"{out.strip()} | server: {server.errors} requests={len(server.requests)}"

    def reuse():
        server = serve("good")
        code, out = run(binary, ca, f"https://localhost:{server.port}/", 2, 10000, 4096)
        ok = code == 0 and out.count(" status 200") == 2 and "reuses 1" in out
        ok = ok and len(server.accepted) == 1 and len(server.requests) == 2
        return ok, "two requests share one connection", (
            f"{out.strip()} | server: accepted ports={server.accepted} requests={server.requests}")

    def timeout(path):
        server = serve("good")
        code, out = run(binary, ca, f"https://localhost:{server.port}{path}", 1, 2000, 4096)
        server.stop.set()
        return timed(code, out, path) if server.requests else (False, f"timeout {path}", f"no request: {out}")

    def stalled_handshake():
        with socket.create_server(("127.0.0.1", 0)) as silent:
            code, out = run(binary, ca, f"https://localhost:{silent.getsockname()[1]}/", 1, 2000, 4096)
        return timed(code, out, "stalled handshake")

    def timed(code, out, name):
        match = re.search(r"elapsed_ms (\d+) timeout ", out)
        ok = code == 0 and bool(match) and 1900 <= int(match[1]) <= 2600
        return ok, f"2-second timeout: {name}", out.strip()

    def too_large():
        server = serve("good")
        code, out = run(binary, ca, f"https://localhost:{server.port}/big", 1, 10000, 4096)
        return code == 0 and "too_large 4096" in out, "response over the size limit refused", out.strip()

    jobs = [
        control, reuse, too_large, stalled_handshake,
        lambda: timeout("/slow"), lambda: timeout("/trickle"),
        lambda: refused("expired certificate", "expired", "Expired", "Expired"),
        lambda: refused("wrong-host certificate", "wrong_host", "HostnameMismatch", "NameMismatch"),
        lambda: refused("self-signed certificate", "self_signed", "UnknownCa", "UnknownIssuer"),
        lambda: refused("unknown-issuer certificate", "unknown_issuer", "UnknownCa", "UnknownIssuer"),
        lambda: refused("good certificate when only the Mac's roots are trusted", "good", "UnknownCa", "UnknownIssuer", roots="system"),
    ]
    with ThreadPoolExecutor(len(jobs)) as pool:
        return [f.result() for f in [pool.submit(job) for job in jobs]]


def main():
    with tempfile.TemporaryDirectory(prefix="blood-tls-") as tmp:
        results = check_local(sys.argv[1], Path(tmp))
    for ok, name, detail in results:
        print(f"{'PASS' if ok else 'FAIL'} {name}\n" + "\n".join(f"     {line}" for line in detail.splitlines()))
    sys.exit(0 if results and all(ok for ok, _, _ in results) else 1)


main()
