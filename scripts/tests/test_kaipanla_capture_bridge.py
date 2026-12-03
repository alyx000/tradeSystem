"""Exercise capture form requests without binding a network port."""

from http.client import HTTPResponse
from socket import socketpair
from types import SimpleNamespace
from urllib.parse import urlencode

from automations.kaipanla_capture_bridge import make_handler
from automations.kaipanla_checkpoint import checkpoint_data


ORIGIN = 'http://127.0.0.1:52345'
PORT = 52345
TOKEN = '/capture-test'


def request_form(handler, origin=None, body=b''):
    method = 'GET' if origin is None else 'POST'
    request = f'{method} {TOKEN} HTTP/1.0\r\nHost: 127.0.0.1:{PORT}\r\n'
    if origin is not None:
        request += (
            f'Origin: {origin}\r\nContent-Type: application/x-www-form-urlencoded\r\n'
            f'Content-Length: {len(body)}\r\n'
        )
    client, server = socketpair()
    with client, server:
        client.sendall((request + '\r\n').encode('ascii') + body)
        handler(server, ('127.0.0.1', 0), SimpleNamespace(server_port=PORT))
        with HTTPResponse(client) as response:
            response.begin()
            return response.status, response.headers, response.read()


def test_browser_form_preserves_same_origin_and_saves_batch(tmp_path):
    fact = '2026-11-27'
    handler = make_handler(TOKEN, tmp_path, fact, 'pytest', 'pipe')
    status, headers, _ = request_form(handler)
    assert status == 200
    assert headers['Referrer-Policy'] == 'same-origin'

    form = urlencode({
        'batch': 'same-origin-batch',
        'page': f'commodity|精选|甲|化工|--|{fact}T21:05:00+08:00',
    }).encode('ascii')
    assert request_form(handler, 'null', form)[0] == 404
    assert request_form(handler, 'http://other.invalid', form)[0] == 404
    assert not checkpoint_data(tmp_path, fact)[1]

    status, _, body = request_form(handler, ORIGIN, form)
    assert status == 200
    assert '批次 same-origin-batch 已保存' in body.decode('utf-8')
    assert list(checkpoint_data(tmp_path, fact)[1]) == ['same-origin-batch']
