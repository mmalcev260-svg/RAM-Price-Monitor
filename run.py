import os
import socket
import sys
import threading
import time
import webbrowser
from urllib.request import ProxyHandler, build_opener

from waitress import create_server

from app import create_app


def bind_server(app, host, port):
    if sys.platform != "win32":
        return create_server(app, host=host, port=port)
    family, kind, protocol, _, address = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)[0]
    listener = socket.socket(family, kind, protocol)
    try:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        listener.bind(address)
        return create_server(app, sockets=[listener])
    except Exception:
        listener.close()
        raise


def open_when_ready(url):
    opener = build_opener(ProxyHandler({}))
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        try:
            with opener.open(url, timeout=1) as response:
                if response.status == 200:
                    break
        except OSError:
            pass
        time.sleep(0.2)
    else:
        print(f"Сервер не подтвердил готовность. Откройте {url} вручную.", flush=True)
        return
    try:
        if webbrowser.open(url):
            return
    except (OSError, webbrowser.Error):
        pass
    print(f"Не удалось открыть браузер. Откройте {url} вручную.", flush=True)


def main():
    host = os.environ.get("RAM_HOST", "127.0.0.1")
    port_value = os.environ.get("RAM_PORT", "8080")
    print("RAM Price Monitor: запуск сервера…", flush=True)
    try:
        port = int(port_value)
        if not 1 <= port <= 65535:
            raise ValueError("RAM_PORT должен быть от 1 до 65535.")
        server = bind_server(create_app(), host, port)
    except OSError as error:
        print(f"Не удалось запустить сервер на {host}:{port_value}: {error}. Проверьте адрес и порт.", file=sys.stderr)
        return 1
    except ValueError as error:
        print(f"Некорректная конфигурация: {error}", file=sys.stderr)
        return 1

    authority = f"[{host}]" if ":" in host else host
    url = f"http://{authority}:{port}/"
    print(f"Сервер запущен: {url}", flush=True)
    if getattr(sys, "frozen", False) and host in {"127.0.0.1", "::1", "localhost"} and os.environ.get("RAM_OPEN_BROWSER") != "0":
        threading.Thread(target=open_when_ready, args=(url,), daemon=True).start()

    try:
        server.run()
    except KeyboardInterrupt:
        print("Сервер остановлен.", flush=True)
    finally:
        server.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
