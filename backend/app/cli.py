"""Utilitários de linha de comando.

  python -m app.cli gen-keys                     # imprime JWT secret e chave Fernet
  python -m app.cli init-db --schema schema.sql  # aplica o schema (idempotente)
  python -m app.cli create-admin --username admin [--password X]
  python -m app.cli rotate-fernet --old-key K    # recriptografa credenciais com a chave atual
"""
from __future__ import annotations

import argparse
import asyncio
import secrets
import string
import sys

from cryptography.fernet import Fernet

from . import db
from .security import hash_password


def gen_password(n: int = 16) -> str:
    alphabet = string.ascii_letters + string.digits + "!@#%*-_"
    while True:
        pw = "".join(secrets.choice(alphabet) for _ in range(n))
        if any(c.islower() for c in pw) and any(c.isupper() for c in pw) and any(c.isdigit() for c in pw):
            return pw


async def _init_db(schema: str) -> None:
    await db.connect()
    await db.apply_schema(schema)
    await db.close()
    print("schema aplicado")


async def _create_admin(username: str, password: str | None, force: bool) -> None:
    await db.connect()
    exists = await db.pool().fetchval("SELECT id FROM users WHERE lower(username)=lower($1)", username)
    if exists and not force:
        print(f"usuário '{username}' já existe (use --force para redefinir a senha)")
        await db.close()
        return
    pw = password or gen_password()
    if exists:
        await db.pool().execute("UPDATE users SET password_hash=$2, role='admin', is_active=TRUE, must_change_pw=TRUE "
                                "WHERE id=$1", exists, hash_password(pw))
    else:
        await db.pool().execute("INSERT INTO users (username, full_name, password_hash, role, must_change_pw) "
                                "VALUES (lower($1), 'Administrador', $2, 'admin', TRUE)", username, hash_password(pw))
    await db.close()
    print(f"usuário administrador: {username}")
    if not password:
        print(f"senha temporária: {pw}")


async def _rotate(old_key: str) -> None:
    from .config import get_settings
    old, new = Fernet(old_key.encode()), Fernet(get_settings().fernet_key.encode())
    await db.connect()
    rows = await db.pool().fetch("SELECT id, username_enc, password_enc FROM servers")
    for r in rows:
        vals = [new.encrypt(old.decrypt(v.encode())).decode() if v else None
                for v in (r["username_enc"], r["password_enc"])]
        await db.pool().execute("UPDATE servers SET username_enc=$2, password_enc=$3 WHERE id=$1", r["id"], *vals)
    await db.close()
    print(f"{len(rows)} servidores recriptografados")


async def _tls_export(spool: str) -> None:
    """Reinstalação: deixa no spool o pedido para reaplicar o certificado salvo no banco."""
    import json
    import os

    from .security import decrypt
    await db.connect()
    try:
        row = await db.pool().fetchrow("SELECT domain, fullchain_pem, key_enc FROM tls_settings WHERE id=1 AND active")
    except Exception:  # noqa: BLE001 - tabela ainda não existe
        row = None
    await db.close()
    if not row:
        return
    tmp = os.path.join(spool, ".req-restore")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"id": "restore-install", "action": "apply", "domain": row["domain"],
                   "fullchain": row["fullchain_pem"], "key": decrypt(row["key_enc"])}, f)
    os.replace(tmp, os.path.join(spool, "request.json"))
    print(row["domain"])


def main() -> None:
    p = argparse.ArgumentParser(prog="webcftv")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("gen-keys")
    i = sub.add_parser("init-db")
    i.add_argument("--schema", required=True)
    a = sub.add_parser("create-admin")
    a.add_argument("--username", default="admin")
    a.add_argument("--password")
    a.add_argument("--force", action="store_true")
    r = sub.add_parser("rotate-fernet")
    r.add_argument("--old-key", required=True)
    t = sub.add_parser("tls-export")
    t.add_argument("--spool", default="/var/lib/webcftv/tls")
    args = p.parse_args()
    if args.cmd == "gen-keys":
        print(f"WEBCFTV_JWT_SECRET={secrets.token_urlsafe(48)}")
        print(f"WEBCFTV_FERNET_KEY={Fernet.generate_key().decode()}")
    elif args.cmd == "init-db":
        asyncio.run(_init_db(args.schema))
    elif args.cmd == "create-admin":
        asyncio.run(_create_admin(args.username, args.password, args.force))
    elif args.cmd == "rotate-fernet":
        asyncio.run(_rotate(args.old_key))
    elif args.cmd == "tls-export":
        asyncio.run(_tls_export(args.spool))
    else:
        sys.exit(2)


if __name__ == "__main__":
    main()
