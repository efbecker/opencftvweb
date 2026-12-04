"""Validação de certificado/chave TLS enviados pelo administrador (Domínio & HTTPS)."""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timezone

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.x509.oid import ExtensionOID, NameOID

MAX_PEM = 64 * 1024
DOMAIN_RE = re.compile(r"^(?=.{4,253}$)([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")
_PEM_CERT = re.compile(rb"-----BEGIN CERTIFICATE-----\s+[A-Za-z0-9+/=\s]+?-----END CERTIFICATE-----")


class TLSError(ValueError):
    pass


@dataclass
class CertInfo:
    domain: str
    fullchain_pem: str
    key_pem: str
    chain_count: int
    issuer: str
    subject: str
    names: list[str]
    not_before: datetime
    not_after: datetime
    sha256: str

    @property
    def days_left(self) -> int:
        return (self.not_after - datetime.now(timezone.utc)).days


def normalize_domain(domain: str) -> str:
    d = (domain or "").strip().lower().rstrip(".")
    d = re.sub(r"^https?://", "", d).split("/")[0]
    if not DOMAIN_RE.match(d):
        raise TLSError("Domínio inválido. Use o nome completo, ex.: cftv.empresa.com.br")
    return d


def covers(names: list[str], domain: str) -> bool:
    for n in names:
        n = n.lower().rstrip(".")
        if n == domain:
            return True
        # curinga cobre exatamente um rótulo: *.empresa.com cobre cftv.empresa.com, não a.b.empresa.com
        if n.startswith("*.") and domain.count(".") >= 2 and domain.split(".", 1)[1] == n[2:]:
            return True
    return False


def _cn(name: x509.Name) -> str:
    attrs = name.get_attributes_for_oid(NameOID.COMMON_NAME) or name.get_attributes_for_oid(NameOID.ORGANIZATION_NAME)
    return attrs[0].value if attrs else name.rfc4514_string()


def validate(domain: str, cert_pem: str, key_pem: str, chain_pem: str = "") -> CertInfo:
    domain = normalize_domain(domain)
    for label, v in (("certificado", cert_pem), ("chave", key_pem), ("cadeia", chain_pem)):
        if v and len(v) > MAX_PEM:
            raise TLSError(f"Arquivo de {label} grande demais")
    blob = (cert_pem or "").encode() + b"\n" + (chain_pem or "").encode()
    blocks = _PEM_CERT.findall(blob)
    if not blocks:
        raise TLSError("Certificado não reconhecido: envie em formato PEM/CRT (texto com BEGIN CERTIFICATE)")
    try:
        certs = [x509.load_pem_x509_certificate(b) for b in blocks]
    except ValueError as e:
        raise TLSError(f"Certificado inválido: {e}") from e
    if "ENCRYPTED" in (key_pem or ""):
        raise TLSError("A chave privada está protegida por senha. Envie a chave sem senha "
                       "(openssl pkey -in chave.key -out chave-sem-senha.key)")
    try:
        key = serialization.load_pem_private_key((key_pem or "").encode(), password=None)
    except (ValueError, TypeError) as e:
        raise TLSError("Chave privada inválida ou protegida por senha (envie PEM/KEY sem senha)") from e

    pub = key.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    idx = next((i for i, c in enumerate(certs) if c.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo) == pub), None)
    if idx is None:
        raise TLSError("A chave privada não corresponde ao certificado enviado")
    leaf = certs.pop(idx)
    # remove duplicatas mantendo a ordem (fullchain + cadeia repetida)
    seen, chain = {leaf.fingerprint(hashes.SHA256())}, []
    for c in certs:
        fp = c.fingerprint(hashes.SHA256())
        if fp not in seen:
            seen.add(fp)
            chain.append(c)

    try:
        names = list(leaf.extensions.get_extension_for_oid(ExtensionOID.SUBJECT_ALTERNATIVE_NAME)
                     .value.get_values_for_type(x509.DNSName))
    except x509.ExtensionNotFound:
        names = []
    if not names:
        names = [a.value for a in leaf.subject.get_attributes_for_oid(NameOID.COMMON_NAME)]
    if not covers(names, domain):
        raise TLSError(f"O certificado não cobre {domain}. Nomes no certificado: {', '.join(names) or '—'}")

    now = datetime.now(timezone.utc)
    nb, na = leaf.not_valid_before_utc, leaf.not_valid_after_utc
    if na <= now:
        raise TLSError(f"Certificado expirado em {na:%d/%m/%Y}")
    if nb > now:
        raise TLSError(f"Certificado só passa a valer em {nb:%d/%m/%Y}")

    pem = lambda c: c.public_bytes(serialization.Encoding.PEM).decode()  # noqa: E731
    key_out = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                serialization.NoEncryption()).decode()
    return CertInfo(
        domain=domain, fullchain_pem="".join(pem(c) for c in [leaf, *chain]), key_pem=key_out,
        chain_count=1 + len(chain), issuer=_cn(leaf.issuer), subject=_cn(leaf.subject), names=names,
        not_before=nb, not_after=na,
        sha256=":".join(f"{b:02X}" for b in leaf.fingerprint(hashes.SHA256())))
