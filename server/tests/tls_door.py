"""Puts encryption in front of the test database, as Supabase's pooler has it, with a certificate that
its own authority signed."""

import contextlib
import datetime as dt
import socket
import ssl
import threading
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

ASKS_FOR_TLS = b"\x00\x00\x00\x08\x04\xd2\x16\x2f"


def make_certificates(folder: Path) -> tuple[Path, Path]:
    """The one of the authority, and the one of `localhost` with its key."""
    now = dt.datetime.now(dt.UTC)

    def make(name, key, issuer, signer, ca):
        return (
            x509.CertificateBuilder()
            .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)]))
            .issuer_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, issuer)]))
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - dt.timedelta(days=1))
            .not_valid_after(now + dt.timedelta(days=1))
            .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True)
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(name)]), critical=False)
            .sign(signer, hashes.SHA256())
        )

    root, own = ec.generate_private_key(ec.SECP256R1()), ec.generate_private_key(ec.SECP256R1())
    pem = serialization.Encoding.PEM
    authority, server = folder / "authority.crt", folder / "server.pem"
    authority.write_bytes(make("test-authority", root, "test-authority", root, True).public_bytes(pem))
    key = own.private_bytes(pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    server.write_bytes(key + make("localhost", own, "test-authority", root, False).public_bytes(pem))
    return authority, server


@contextlib.contextmanager
def open_door(server: Path, to_port: int):
    """Gives its port. It lets nobody in without encryption."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(server)

    def pump(source, target):
        with contextlib.suppress(OSError, ValueError):
            while data := source.recv(65536):
                target.sendall(data)
        with contextlib.suppress(OSError):
            target.shutdown(socket.SHUT_RDWR)

    def serve(visitor):
        with contextlib.suppress(OSError), visitor:
            if visitor.recv(8, socket.MSG_WAITALL) != ASKS_FOR_TLS:
                return
            visitor.sendall(b"S")
            with (
                context.wrap_socket(visitor, server_side=True) as safe,
                socket.create_connection(("localhost", to_port)) as inside,
            ):
                back = threading.Thread(target=pump, args=[inside, safe], daemon=True)
                back.start()
                pump(safe, inside)
                back.join(5)

    def listen(door):
        with contextlib.suppress(OSError):
            while True:
                threading.Thread(target=serve, args=[door.accept()[0]], daemon=True).start()

    with socket.create_server(("127.0.0.1", 0)) as door:
        threading.Thread(target=listen, args=[door], daemon=True).start()
        yield door.getsockname()[1]
