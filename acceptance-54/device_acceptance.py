"""Shared transport and reference decisions for the isolated SE100 tests."""
from http.client import HTTPConnection
from http.cookies import SimpleCookie
import json
import socket
from uuid import uuid4


ENDPOINT = "/api/v1/demo/domestic-expense"
PAGE = "/demo/domestic-expense"
PEOPLE = {"JP-001":"引 輝美", "JP-002":"麗 登", "JP-003":"永 愛", "JP-004":"真紅 瑛士"}
EXPECTED = {
    "JP-001": ("ready_for_approval", "ready_for_approval"),
    "JP-002": ("hold_addressee", "ready_for_approval"),
    "JP-003": ("hold_evidence", "hold_evidence"),
    "JP-004": ("return_for_correction", "return_for_correction"),
}


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


class LocalConnection(HTTPConnection):
    def __init__(self, path, timeout=8):
        super().__init__("localhost", timeout=timeout)
        self.path = str(path)

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.path)


class Browser:
    def __init__(self, sock):
        self.sock = sock
        self.cookies = SimpleCookie()
        self.token = ""

    def request(self, path, body=None, *, timeout=8):
        connection = LocalConnection(self.sock, timeout)
        headers = {"Cookie": "; ".join(f"{k}={v.value}" for k, v in self.cookies.items())}
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers.update({"Content-Type": "application/json", "X-CSRF-Token": self.token,
                            "Idempotency-Key": uuid4().hex})
        try:
            connection.request("GET" if body is None else "POST", path, data, headers)
            response = connection.getresponse()
            result = response.read()
            for key, value in response.getheaders():
                if key.lower() == "set-cookie":
                    self.cookies.load(value)
            require(response.status == 200, f"{path} HTTP {response.status}")
            return result
        finally:
            connection.close()

    def json(self, path, body=None, *, timeout=8):
        return json.loads(self.request(path, body, timeout=timeout))
