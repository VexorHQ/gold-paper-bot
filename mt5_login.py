#!/usr/bin/env python3
"""Secure MT5 login for Gold Scalper.

Usage (on the bot machine only, never via the public dashboard):
  .venv/bin/python mt5_login.py            # prompts; password hidden
  .venv/bin/python mt5_login.py --status   # masked login + connected?
  .venv/bin/python mt5_login.py --logout   # delete local session token

Password: getpass (no echo), memory only, never saved/logged.
Saved: mt5direct session token in .exness-session.json (0600, gitignored).
"""
import getpass, json, os, sys
import exness_adapter as ea

def status():
    print(json.dumps({"server": ea.SERVER,
                      "account_login_masked": ea.masked_login(),
                      "session_saved": os.path.exists(ea.SESSION),
                      "auth_method": "session_token"}, indent=2))

if __name__ == "__main__":
    if "--status" in sys.argv:
        status(); raise SystemExit(0)
    if "--logout" in sys.argv:
        if os.path.exists(ea.SESSION):
            os.remove(ea.SESSION); print("Session MT5 dihapus. Bot tidak bisa login sampai login ulang.")
        else:
            print("Tidak ada session tersimpan.")
        raise SystemExit(0)
    server = input(f"Server MT5 [{ea.SERVER}]: ").strip() or ea.SERVER
    login = input("Login MT5 (nomor akun): ").strip()
    password = getpass.getpass("Password MT5 (tidak tampil): ")
    try:
        c = ea.login_with_password(server, login, password)
        acc = ea.account_summary(c).account
        print(f"Login berhasil: {server} · akun {ea.masked_login()} · {acc.currency}")
    finally:
        password = ""
