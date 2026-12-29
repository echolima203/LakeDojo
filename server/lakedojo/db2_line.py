"""Talks to a Db2 server, in the protocol that all of them speak (DRDA).

IBM's own driver has no build for Linux on ARM, which is what Docker runs on a Mac, and the
drivers in plain Python can lose rows. So this has the small part that reading needs: signing in,
and getting the rows of one SELECT. Nothing is ever committed.

The protocol is an open standard: https://pubs.opengroup.org/onlinepubs/9699939699/toc.pdf
"""

import secrets
import socket
import struct
import time
from collections import deque
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal

from cryptography.hazmat.decrepit.ciphers.algorithms import TripleDES
from cryptography.hazmat.primitives.ciphers import Cipher, modes
from cryptography.hazmat.primitives.padding import PKCS7

# Commands and answers
EXCSAT, ACCSEC, ACCSECRD, SECCHK, SECCHKRM, ACCRDB = 0x1041, 0x106D, 0x14AC, 0x106E, 0x1219, 0x2001
ACCRDBRM, PRPSQLSTT, SQLSTT, SQLDARD, SQLCARD = 0x2201, 0x200D, 0x2414, 0x2411, 0x2408
OPNQRY, CNTQRY, OPNQRYRM, QRYDSC, QRYDTA = 0x200C, 0x2006, 0x2205, 0x241A, 0x241B
ENDQRYRM, EXTDTA, RDBNFNRM, RDBATHRM = 0x220B, 0x146C, 0x2211, 0x22CB
MESSAGE_FOLLOWS = {0x2213, 0x221A}
# Their parts
SECMEC, SECTKN, SECCHKCD, USRID, PASSWORD, RDBNAM = 0x11A2, 0x11DC, 0x11A4, 0x11A0, 0x11A1, 0x2110
TYPDEFNAM, TYPDEFOVR, PKGNAMCSN, QRYINSID, SVRCOD = 0x002F, 0x0035, 0x2113, 0x215B, 0x1149

PLAIN, ENCRYPTED = 3, 9
"""How the name and the password travel."""
PRIME = 0xC62112D73EE613F0947AB31F0F6846A1BFF5B3A4CA0D60BC1E4C7A0D8C16B3E3
BASE = 0x4690FA1F7B9E1D4442C86C9114603FDECF071EDCEC5F626E21E256AED9EA34E4
"""The two numbers of the key exchange, which the protocol fixes."""

BLOCK = 32767
MAX_QUERY = 32_000
CODE_PAGES = {
    1208: "utf-8", 1200: "utf-16-be", 819: "latin-1", 912: "iso8859-2", 913: "iso8859-3",
    914: "iso8859-4", 915: "iso8859-5", 1089: "iso8859-6", 813: "iso8859-7", 916: "iso8859-8",
    920: "iso8859-9", 923: "iso8859-15", 943: "cp932", 1386: "gbk", 970: "euc_kr", 954: "euc_jp",
}  # fmt: skip


class Db2Error(Exception):
    def __init__(self, message: str, code: int = 0, tokens: str = "") -> None:
        super().__init__(message)
        self.code, self.tokens = code, tokens


class _NotAllHere(Exception):
    """The rest of this row is in the next answer."""


@dataclass
class Column:
    name: str
    kind: int
    """The SQL type. An odd number is one that can be empty."""
    size: int
    precision: int
    scale: int
    code_page: int


class Line:
    def __init__(self, sock: socket.socket, seconds: float) -> None:
        self.sock = sock
        self.set_seconds(seconds)
        self.order = "little"
        self.code_pages = {"one": 1208, "mixed": 1208, "two": 1200}
        self.package = b""

    def set_seconds(self, seconds: float) -> None:
        self.until = time.monotonic() + seconds

    def stop(self) -> None:
        """Can be called from another thread."""
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass  # It is already closed.

    def close(self) -> None:
        # Without the line, the server undoes the transaction.
        self.sock.close()

    # Signing in

    def sign_in(self, database: str, user: str, password: str) -> None:
        # The published version of the protocol, which old and new servers all speak. In it, a
        # DECFLOAT comes as a DOUBLE.
        levels = {0x1403: 7, 0x2407: 7, 0x1474: 5, 0x240F: 7, 0x1440: 7}
        about = b"".join(struct.pack(">HH", *level) for level in levels.items())
        name = _part(RDBNAM, _old(database.ljust(18)))
        secret = secrets.randbelow(PRIME - 2) + 2
        ours = pow(BASE, secret, PRIME).to_bytes(32, "big")
        self._send(
            (EXCSAT, _part(0x115E, _old("LakeDojo")) + _part(0x1404, about)),
            (ACCSEC, _part(SECMEC, _two(ENCRYPTED)) + name + _part(SECTKN, ours)),
        )
        answer = self._answer().get(ACCSECRD, {})
        way = int.from_bytes(answer.get(SECMEC, b"")[:2], "big")
        if way == ENCRYPTED and SECTKN in answer:
            theirs = answer[SECTKN]
            shared = pow(int.from_bytes(theirs, "big"), secret, PRIME).to_bytes(32, "big")
            user_part, password_part = (
                _part(SECTKN, _encrypt(_old(text), shared[12:20], theirs[12:20])) for text in (user, password)
            )
        elif way == PLAIN:
            self._send((ACCSEC, _part(SECMEC, _two(PLAIN)) + name))
            self._answer()
            user_part, password_part = _part(USRID, _old(user)), _part(PASSWORD, _old(password))
        else:
            raise Db2Error("The server wants a way to sign in that LakeDojo doesn't know.")
        self._send(
            (SECCHK, _part(SECMEC, _two(way)) + name + user_part + password_part),
            (
                ACCRDB,
                name
                + _part(0x210F, _two(0x2407))
                + _part(0x112E, _old("SQL12010"))
                + _part(TYPDEFNAM, _old("QTDSQLX86"))
                + _part(
                    TYPDEFOVR,
                    _part(0x119C, _two(1208)) + _part(0x119D, _two(1200)) + _part(0x119E, _two(1208)),
                ),
            ),
        )
        answer = self._answer()
        if ACCRDBRM not in answer:
            raise Db2Error(f"There is no database {database} there, or this account may not use it.")
        kind = (answer[ACCRDBRM].get(TYPDEFNAM) or b"").decode("cp500")
        if kind == "QTDSQL370" or kind == "QTDSQL400":
            raise Db2Error("Db2 for z/OS and Db2 for i don't work yet.")
        self.order = "little" if kind == "QTDSQLX86" else "big"
        for number, value in _parts(answer[ACCRDBRM].get(TYPDEFOVR, b"")):
            which = {0x119C: "one", 0x119D: "two", 0x119E: "mixed"}.get(number)
            if which:
                self.code_pages[which] = int.from_bytes(value, "big")
        # Every Db2 has this package for queries that it doesn't know yet.
        package = _old(f"{database:<18}{'NULLID':<18}{'SYSSH200':<18}")
        self.package = _part(PKGNAMCSN, package + b"SYSLVL01" + _two(65))

    # Queries

    def query(self, sql: str) -> tuple[list[Column], Iterator[list[tuple]]]:
        """The columns, and the rows in parts. Only a SELECT gets past the first step of the second."""
        text = sql.encode()
        if len(text) > MAX_QUERY:
            raise Db2Error("This query is too long.")
        statement = b"\x00" + len(text).to_bytes(4, "big") + text + b"\xff"
        self._send(
            (PRPSQLSTT, self.package + _part(0x2116, b"\xf1") + _part(0x2146, b"\x00")), (SQLSTT, statement)
        )
        columns: list[Column] = []
        for code, data in self._objects():
            if code == SQLDARD:
                columns = self._read_columns(_Reader(data))
            else:
                self._check(code, data)
        return columns, self._rows(columns)

    def _rows(self, columns: list[Column]) -> Iterator[list[tuple]]:
        size = _part(0x2114, BLOCK.to_bytes(4, "big"))
        self._send((OPNQRY, self.package + size + _part(0x215D, b"\x01")))
        rest, outside, readers, instance, ended = b"", deque(), None, bytes(8), False
        while True:
            for code, data in self._objects():
                if code == OPNQRYRM:
                    instance = dict(_parts(data)).get(QRYINSID, instance)
                elif code == QRYDSC:
                    readers = self._readers(data, columns)
                elif code == QRYDTA:
                    rest += data
                elif code == EXTDTA:
                    outside.append(data)
                elif code == ENDQRYRM:
                    ended = True
                else:
                    self._check(code, data)
            if readers is None:
                raise Db2Error("Only one SELECT can be used here.")
            rows, used = self._read_rows(rest, readers, outside)
            rest = rest[used:]
            if ended:
                if rest or outside:
                    raise Db2Error("The server sent something that LakeDojo can't read.")
                yield rows
                return
            yield rows
            more = _part(QRYINSID, instance) + _part(0x2148, b"\x02")
            self._send((CNTQRY, self.package + size + more))

    def _read_rows(self, data: bytes, readers: list, outside: deque) -> tuple[list[tuple], int]:
        rows, reader, used = [], _Reader(data), 0
        while used < len(data):
            waiting = len(outside)
            taken: list[bytes] = []
            try:
                self._check(SQLCARD, reader)
                if reader.take(1) == b"\x00":
                    rows.append(tuple(read(reader, outside, taken) for read in readers))
                used = reader.at
            except _NotAllHere:
                # What this row already took from there is for its next try.
                outside.extendleft(reversed(taken))
                assert len(outside) == waiting
                break
        return rows, used

    def _readers(self, data: bytes, columns: list[Column]) -> list:
        """What reads each of the columns, from the description of the rows."""
        found, at = [], 0
        while at < len(data):
            length, kind = data[at], data[at + 1]
            if kind in (0x76, 0x7F):
                found += [data[i : i + 3] for i in range(at + 3, at + length, 3)]
            elif kind != 0x71:
                raise Db2Error("The server sent something that LakeDojo can't read.")
            at += length
        if len(found) != len(columns):
            raise Db2Error("The server sent something that LakeDojo can't read.")
        return [self._reader(*one) for one in zip(found, columns, strict=True)]

    def _reader(self, about: bytes, column: Column):
        kind, empty = about[0] & 0xFE, about[0] & 1
        size = int.from_bytes(about[1:], "big")
        read = self._value(kind, size, column)
        if not empty:
            return read
        return lambda reader, *more: None if reader.take(1)[0] & 0x80 else read(reader, *more)

    def _value(self, kind: int, size: int, column: Column):
        order, sign = self.order, "<" if self.order == "little" else ">"
        page = {0x30: "one", 0x32: "one", 0x34: "one", 0xCA: "one", 0x36: "two", 0x38: "two"}
        page |= {0x3A: "two", 0xCC: "two"}
        encoding = _encoding(column.code_page or self.code_pages[page.get(kind, "mixed")])
        if kind in (0x02, 0x04, 0x16):
            return lambda reader, *_: int.from_bytes(reader.take(size), order, signed=True)
        if kind in (0x0A, 0x0C):
            shape = struct.Struct(sign + ("d" if kind == 0x0A else "f"))
            return lambda reader, *_: shape.unpack(reader.take(shape.size))[0]
        if kind == 0x0E:
            digits, scale = size >> 8, size & 0xFF
            return lambda reader, *_: _packed(reader.take(digits // 2 + 1), scale)
        if kind == 0xBE:
            return lambda reader, *_: any(reader.take(size))
        if kind == 0x20:
            return lambda reader, *_: date.fromisoformat(reader.take(size).decode())
        if kind == 0x22:
            return lambda reader, *_: reader.take(size).decode().replace(".", ":")
        if kind == 0x24:
            return lambda reader, *_: _moment(reader.take(size).decode())
        if kind in (0x26, 0xC0):
            return lambda reader, *_: reader.take(size & 0x7FFF)
        if kind in (0x28, 0x2A, 0xC2):
            return lambda reader, *_: reader.take(reader.number(2))
        if kind in (0x30, 0x3C):
            return lambda reader, *_: reader.take(size).decode(encoding)
        if kind == 0x36:
            return lambda reader, *_: reader.take(size * 2).decode(encoding)
        if kind in (0x32, 0x34, 0x3E, 0x40):
            return lambda reader, *_: reader.take(reader.number(2)).decode(encoding)
        if kind in (0x38, 0x3A):
            return lambda reader, *_: reader.take(reader.number(2) * 2).decode(encoding)
        if kind in (0xC8, 0xCA, 0xCC, 0xCE):
            return _outside(size & 0x7FFF, None if kind == 0xC8 else encoding)
        raise Db2Error(f"LakeDojo can't read the type of the column {column.name}. Leave it out, or CAST it.")

    def _read_columns(self, reader: "_Reader") -> list[Column]:
        self._check(SQLCARD, reader)
        if reader.take(1) != b"\xff":
            reader.take(12)
            for _ in range(3):
                reader.text()
        columns = []
        for number in range(reader.number(2, self.order)):
            precision, scale = reader.number(2, self.order), reader.number(2, self.order)
            size, kind = reader.number(8, self.order), reader.number(2, self.order)
            code_page = reader.number(2)
            name = ""
            if reader.take(1) != b"\xff":
                reader.take(2)
                names = [reader.text() for _ in range(6)]
                name = names[0] or names[1]
                if reader.take(3) != b"\xff\xff\xff":  # What we didn't ask for.
                    raise Db2Error("The server sent something that LakeDojo can't read.")
            columns.append(Column(name or str(number + 1), kind, size, precision, scale, code_page))
        return columns

    # Messages

    def _check(self, code: int, data: "bytes | _Reader") -> None:
        """Raises what went wrong, if something did."""
        if code == SQLCARD:
            reader = data if isinstance(data, _Reader) else _Reader(data)
            if reader.take(1) == b"\xff":
                return
            problem = reader.number(4, self.order, signed=True)
            state = reader.take(5).decode("latin-1")
            reader.take(8)
            tokens = ""
            if reader.take(1) != b"\xff":
                reader.take(6 * 4 + 11)
                reader.text()
                words = [reader.text(raw=True) for _ in range(2)]
                tokens = (words[0] or words[1]).replace(b"\xff", b";").decode(errors="replace")
            if reader.take(1) != b"\xff":
                raise Db2Error("The server sent something that LakeDojo can't read.")
            if problem < 0:
                about = tokens.replace(";", ", ").strip()
                raise Db2Error(f"SQL{-problem:04d}N, state {state}: {about}".rstrip(": "), problem, tokens)
        elif code == SECCHKRM:
            if dict(_parts(data)).get(SECCHKCD, b"\0") != b"\0":
                raise Db2Error("The user name or the password is wrong, or the account is locked.")
        elif code == RDBNFNRM:
            raise Db2Error("There is no such database there.")
        elif code == RDBATHRM:
            raise Db2Error("This account may not use that database.")
        elif code not in MESSAGE_FOLLOWS and dict(_parts(data)).get(SVRCOD, b"\0\0") >= b"\0\x08":
            raise Db2Error(f"The server refused it (code {code:04X}).")

    def _answer(self) -> dict[int, dict[int, bytes]]:
        found = {}
        for code, data in self._objects():
            self._check(code, data)
            found[code] = dict(_parts(data))
        return found

    def _send(self, *commands: tuple[int, bytes]) -> None:
        """All of them go at once, and the server answers them in this order."""
        out, number = b"", 1
        for at, (code, data) in enumerate(commands):
            last = at == len(commands) - 1
            follows = not last and commands[at + 1][0] == SQLSTT
            flags = (3 if code == SQLSTT else 1) | (0 if last else 0x40) | (0x10 if follows else 0)
            message = _part(code, data)
            out += struct.pack(">HBBH", len(message) + 6, 0xD0, flags, number) + message
            number += not follows
        self._set_limit()
        self.sock.sendall(out)

    def _objects(self) -> Iterator[tuple[int, bytes]]:
        """The answer to what was sent, up to where the server waits for us."""
        more = True
        while more:
            length, magic, flags, _ = struct.unpack(">HBBH", self._receive(6))
            if magic != 0xD0:
                raise Db2Error("This is not a Db2 server.")
            more = bool(flags & 0x40)
            data = self._receive((length & 0x7FFF) - 6)
            while length & 0x8000:
                length = int.from_bytes(self._receive(2), "big")
                data += self._receive((length & 0x7FFF) - 2)
            yield from _parts(data)

    def _set_limit(self) -> None:
        left = self.until - time.monotonic()
        if left <= 0:
            raise TimeoutError("it took too long.")
        self.sock.settimeout(left)

    def _receive(self, size: int) -> bytes:
        parts = bytearray()
        while len(parts) < size:
            self._set_limit()
            part = self.sock.recv(size - len(parts))
            if not part:
                raise Db2Error("The server closed the line.")
            parts += part
        return bytes(parts)


class _Reader:
    def __init__(self, data: bytes) -> None:
        self.data, self.at = data, 0

    def take(self, size: int) -> bytes:
        end = self.at + size
        if end > len(self.data):
            raise _NotAllHere
        part = self.data[self.at : end]
        self.at = end
        return part

    def number(self, size: int, order: str = "big", signed: bool = False) -> int:
        return int.from_bytes(self.take(size), order, signed=signed)

    def text(self, raw: bool = False):
        part = self.take(self.number(2))
        return part if raw else part.decode(errors="replace")


def _two(number: int) -> bytes:
    return number.to_bytes(2, "big")


def _old(text: str) -> bytes:
    """The code page that these servers start with."""
    try:
        return text.encode("cp500")
    except UnicodeEncodeError:
        raise Db2Error("Db2 can only use Western letters in these names and passwords.") from None


def _part(code: int, data: bytes) -> bytes:
    return struct.pack(">HH", len(data) + 4, code) + data


def _parts(data: bytes) -> Iterator[tuple[int, bytes]]:
    at = 0
    while at + 4 <= len(data):
        length, code = struct.unpack_from(">HH", data, at)
        if length & 0x8000:
            # A long one: its real length comes next, or it is all of the rest.
            extra = (length & 0x7FFF) - 4
            start = at + 4 + extra
            end = start + int.from_bytes(data[at + 4 : start], "big") if extra else len(data)
        else:
            start, end = at + 4, at + max(length, 4)
        yield code, data[start:end]
        at = end


def _encrypt(data: bytes, key: bytes, start: bytes) -> bytes:
    # The protocol fixes DES. It keeps a password from being read by chance, and only a line
    # with TLS keeps it safe.
    padder = PKCS7(64).padder()
    encryptor = Cipher(TripleDES(key * 3), modes.CBC(start)).encryptor()
    return encryptor.update(padder.update(data) + padder.finalize()) + encryptor.finalize()


def _encoding(code_page: int) -> str:
    return CODE_PAGES.get(code_page, f"cp{code_page}")


def _packed(data: bytes, scale: int) -> Decimal:
    text = data.hex()
    return Decimal(f"{'-' if text[-1] in 'bd' else ''}{text[:-1]}E-{scale}")


def _moment(text: str) -> datetime:
    """2026-01-31-10.00.01.123456789012, with any number of digits at the end."""
    hour, off = text[11:13], timedelta(0)
    if hour == "24":
        hour, off = "00", timedelta(days=1)
    digits = text[20:26].strip().ljust(6, "0")
    return datetime.fromisoformat(f"{text[:10]} {hour}:{text[14:16]}:{text[17:19]}.{digits}") + off


def _outside(size: int, encoding: str | None):
    """A large value: the row only has its length, and it comes after the row."""

    def read(reader: _Reader, outside: deque, taken: list[bytes]):
        if not reader.number(size):
            return b"" if encoding is None else ""
        if not outside:
            raise _NotAllHere
        taken.append(outside.popleft())
        value = taken[-1][1:]
        return value if encoding is None else value.decode(encoding)

    return read
