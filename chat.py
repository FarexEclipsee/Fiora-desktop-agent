import os
import socket
import sys

HOST = "127.0.0.1"
PORT = 47821
LOG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fiora.log")


def send_message(msg: str) -> None:
    log_pos = os.path.getsize(LOG_PATH) if os.path.exists(LOG_PATH) else 0
    try:
        with socket.create_connection((HOST, PORT), timeout=60.0) as s:
            s.sendall((msg.strip() + "\n").encode("utf-8"))
            resp = b""
            while not resp.endswith(b"\n"):
                chunk = s.recv(4096)
                if not chunk:
                    break
                resp += chunk
    except ConnectionRefusedError:
        print("[!] Can't reach Fiora. Restart Fiora first (right-click the pill -> Restart Fiora).")
        return
    except Exception as e:
        print(f"[!] Connection error: {e}")
        return

    reply_status = resp.decode("utf-8", errors="ignore").strip()
    if reply_status != "DONE":
        if reply_status and reply_status != "EMPTY":
            print(reply_status)
        return

    # Print Fiora's spoken reply straight from fiora.log
    if os.path.exists(LOG_PATH):
        try:
            with open(LOG_PATH, "r", encoding="utf-8", errors="ignore") as lf:
                lf.seek(log_pos)
                new_text = lf.read()
            for line in new_text.splitlines():
                if line.startswith("Fiora:"):
                    print(line)
        except Exception:
            pass


def main() -> None:
    if len(sys.argv) > 1:
        send_message(" ".join(sys.argv[1:]))
        return

    print("=== Fiora Terminal Chat ===")
    print("Type anything to talk to Fiora (even while mic is off in standby).")
    print("Commands: wake | sleep | mic | exit\n")
    while True:
        try:
            msg = input("You > ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nClosed chat window (Fiora stays running in the background).")
            break
        if not msg:
            continue
        if msg.lower() in ("exit", "quit", "q"):
            break
        send_message(msg)


if __name__ == "__main__":
    main()
