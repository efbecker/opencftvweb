"""Domínio & HTTPS: validação do certificado e o auxiliar privilegiado webcftv-tls."""
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from cryptography.x509.oid import NameOID

from app.tlsutil import TLSError, covers, validate

HELPER = os.path.join(os.path.dirname(__file__), "..", "..", "deploy", "bin", "webcftv-tls")
TEMPLATE = os.path.join(os.path.dirname(__file__), "..", "..", "deploy", "apache", "webcftv.conf")


def _pem(obj):
    if isinstance(obj, x509.Certificate):
        return obj.public_bytes(serialization.Encoding.PEM).decode()
    return obj.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL,
                             serialization.NoEncryption()).decode()


def make_chain(names=("*.armazem.cloud", "armazem.cloud"), days=(-1, 135)):
    now = datetime.now(timezone.utc)
    ca_key = ec.generate_private_key(ec.SECP256R1())
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Teste CA 2025")])
    ca = (x509.CertificateBuilder().subject_name(ca_name).issuer_name(ca_name).public_key(ca_key.public_key())
          .serial_number(1).not_valid_before(now - timedelta(days=10)).not_valid_after(now + timedelta(days=900))
          .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
          .sign(ca_key, hashes.SHA256()))
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    leaf = (x509.CertificateBuilder().subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, names[0])]))
            .issuer_name(ca_name).public_key(key.public_key()).serial_number(2)
            .not_valid_before(now + timedelta(days=days[0])).not_valid_after(now + timedelta(days=days[1]))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(n) for n in names]), critical=False)
            .sign(ca_key, hashes.SHA256()))
    return _pem(leaf), _pem(key), _pem(ca)


def test_covers_wildcard():
    assert covers(["*.armazem.cloud"], "cftv.armazem.cloud")
    assert not covers(["*.armazem.cloud"], "a.b.armazem.cloud")
    assert not covers(["*.armazem.cloud"], "armazem.cloud")
    assert covers(["armazem.cloud"], "armazem.cloud")


def test_validate_fullchain_and_separate_chain():
    leaf, key, ca = make_chain()
    info = validate("https://CFTV.armazem.cloud/", leaf + ca, key)
    assert info.domain == "cftv.armazem.cloud"
    assert info.chain_count == 2 and info.issuer == "Teste CA 2025"
    assert info.names == ["*.armazem.cloud", "armazem.cloud"]
    assert 130 <= info.days_left <= 135 and len(info.sha256) == 95
    assert "BEGIN PRIVATE KEY" in info.key_pem  # normalizado para PKCS#8
    # cadeia em arquivo separado, e certificado folha fora de ordem
    assert validate("cftv.armazem.cloud", ca + leaf, key).fullchain_pem.startswith(leaf)
    assert validate("cftv.armazem.cloud", leaf, key, ca).chain_count == 2


@pytest.mark.parametrize("case,msg", [
    ("other_key", "não corresponde"),
    ("domain", "não cobre"),
    ("expired", "expirado"),
    ("encrypted", "senha"),
    ("garbage", "PEM"),
])
def test_validate_rejects(case, msg):
    leaf, key, ca = make_chain()
    domain = "cftv.armazem.cloud"
    if case == "other_key":
        key = make_chain()[1]
    elif case == "domain":
        domain = "cftv.outra.com"
    elif case == "expired":
        leaf, key, ca = make_chain(days=(-200, -1))
    elif case == "encrypted":
        k = serialization.load_pem_private_key(key.encode(), None)
        key = k.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                              serialization.BestAvailableEncryption(b"x")).decode()
    elif case == "garbage":
        leaf = "isto não é um certificado"
    with pytest.raises(TLSError, match=msg):
        validate(domain, leaf, key)


@pytest.fixture
def helper_env(tmp_path):
    spool, tls, site = tmp_path / "spool", tmp_path / "tls", tmp_path / "site.conf"
    spool.mkdir()
    site.write_text("SITE ORIGINAL\n")
    (tmp_path / "default.json").write_text(json.dumps({"domain": "opencftv", "cert": "/ss.crt", "key": "/ss.key"}))
    env = dict(os.environ, WEBCFTV_TLS_SPOOL=str(spool), WEBCFTV_TLS_DIR=str(tls), WEBCFTV_TLS_TEMPLATE=TEMPLATE,
               WEBCFTV_TLS_DEFAULTS=str(tmp_path / "default.json"), WEBCFTV_TLS_SITE=str(site),
               WEBCFTV_TLS_CONFIGTEST="true", WEBCFTV_TLS_RELOAD="true")
    return env, spool, tls, site


def _process(env, spool, req):
    (spool / "request.json").write_text(json.dumps(req))
    p = subprocess.run([sys.executable, HELPER, "process"], env=env, capture_output=True, text=True)
    assert not (spool / "request.json").exists()
    return json.loads((spool / f"result-{req['id']}.json").read_text()), p


def test_helper_apply_rollback_and_reset(helper_env):
    env, spool, tls, site = helper_env
    leaf, key, ca = make_chain()
    info = validate("cftv.armazem.cloud", leaf + ca, key)
    req = {"id": "abcdefgh1", "action": "apply", "domain": info.domain, "fullchain": info.fullchain_pem,
           "key": info.key_pem}
    r, _ = _process(env, spool, req)
    assert r["ok"], r
    conf = site.read_text()
    assert "ServerName cftv.armazem.cloud" in conf and "https://cftv.armazem.cloud/$1" in conf
    assert f"SSLCertificateFile    {tls}/fullchain.pem" in conf
    assert oct((tls / "privkey.pem").stat().st_mode & 0o777) == "0o600"

    # configtest falhando: nada muda
    before = site.read_text()
    bad = dict(env, WEBCFTV_TLS_CONFIGTEST="false")
    other = validate("noc.armazem.cloud", *make_chain()[:2])
    r, _ = _process(bad, spool, {**req, "id": "abcdefgh2", "domain": other.domain,
                                 "fullchain": other.fullchain_pem, "key": other.key_pem})
    assert not r["ok"] and "configtest" in r["message"]
    assert site.read_text() == before and (tls / "fullchain.pem").read_text() == info.fullchain_pem

    # o auxiliar revalida por conta própria: domínio malicioso e chave trocada são recusados
    r, _ = _process(env, spool, {**req, "id": "abcdefgh3", "domain": "x.com\n</VirtualHost>"})
    assert not r["ok"] and "domínio" in r["message"]
    r, _ = _process(env, spool, {**req, "id": "abcdefgh4", "key": other.key_pem})
    assert not r["ok"] and "não corresponde" in r["message"]

    r, _ = _process(env, spool, {"id": "abcdefgh5", "action": "reset"})
    assert r["ok"]
    conf = site.read_text()
    assert "ServerName opencftv" in conf and "https://%{HTTP_HOST}/$1" in conf and "/ss.crt" in conf
    assert not (tls / "privkey.pem").exists()


def test_helper_ignores_symlinked_request(helper_env, tmp_path):
    env, spool, tls, site = helper_env
    secret = tmp_path / "segredo"
    secret.write_text('{"id": "abcdefgh9", "action": "reset"}')
    (spool / "request.json").symlink_to(secret)
    p = subprocess.run([sys.executable, HELPER, "process"], env=env, capture_output=True, text=True)
    assert p.returncode == 1 and site.read_text() == "SITE ORIGINAL\n"
