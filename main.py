"""ULTRON Subsystem Orchestrator & Dual Server (HTTPS + HTTP).

Runs both:
- HTTPS on Port 8443 (Secure TLS/WSS)
- HTTP on Port 8080 (Accessible, zero ERR_EMPTY_RESPONSE)
"""

import asyncio
import datetime
import ipaddress
import os
import shutil
import socket
import subprocess
from pathlib import Path
import uvicorn
from config import (
    ALLOW_LAN_ACCESS,
    DEVICE_NAME,
    HOST,
    LAN_BIND_HOST,
    SSL_CA_CERT_PATH,
    SSL_CA_KEY_PATH,
    SSL_CERT_PATH,
    SSL_ENABLED,
    SSL_KEY_PATH,
    USER_NAME,
    get_local_hostnames,
    get_local_lan_ips,
)

HTTP_PORT = 8080
HTTPS_PORT = 8443


def _desired_tls_sans() -> tuple[set[str], set[str]]:
    dns_sans: set[str] = {"localhost"}
    ip_sans: set[str] = {"127.0.0.1", "::1"}
    for hn in get_local_hostnames():
        dns_sans.add(hn)
    if ALLOW_LAN_ACCESS:
        for ip in get_local_lan_ips():
            ip_sans.add(ip)
    return dns_sans, ip_sans


def _cert_matches_ca_and_sans(
    cert_path: Path, key_path: Path, ca_cert_path: Path, desired_dns: set[str], desired_ips: set[str]
) -> bool:
    if not (cert_path.exists() and key_path.exists() and ca_cert_path.exists()):
        return False
    try:
        from cryptography import x509

        leaf = x509.load_pem_x509_certificate(cert_path.read_bytes())
        ca = x509.load_pem_x509_certificate(ca_cert_path.read_bytes())
        if leaf.issuer != ca.subject:
            return False
        if leaf.not_valid_after_utc <= datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(days=7):
            return False
        san_ext = leaf.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        existing_dns = {d.lower() for d in san_ext.get_values_for_type(x509.DNSName)}
        existing_ips = {str(ip) for ip in san_ext.get_values_for_type(x509.IPAddress)}
        if not {d.lower() for d in desired_dns}.issubset(existing_dns):
            return False
        if not desired_ips.issubset(existing_ips):
            return False
        return True
    except Exception:
        return False


def _ensure_local_ca(ca_cert_path: Path, ca_key_path: Path) -> bool:
    if ca_cert_path.exists() and ca_key_path.exists():
        return True
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    ca_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([
        x509.NameAttribute(NameOID.COMMON_NAME, "ULTRON Local Root CA"),
        x509.NameAttribute(NameOID.ORGANIZATION_NAME, "ULTRON Local"),
    ])
    now = datetime.datetime.now(datetime.timezone.utc)
    ca_cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=3650))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                key_encipherment=False,
                content_commitment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=True,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()), critical=False)
        .sign(ca_key, hashes.SHA256())
    )
    ca_key_path.parent.mkdir(parents=True, exist_ok=True)
    with open(ca_key_path, "wb") as f:
        f.write(
            ca_key.private_bytes(
                encoding=serialization.Encoding.PEM,
                format=serialization.PrivateFormat.TraditionalOpenSSL,
                encryption_algorithm=serialization.NoEncryption(),
            )
        )
    os.chmod(ca_key_path, 0o600)
    with open(ca_cert_path, "wb") as f:
        f.write(ca_cert.public_bytes(serialization.Encoding.PEM))
    print(f"[ULTRON] Generated Local Root CA at {ca_cert_path}")
    return True


def ensure_tls_certificates(
    cert_path: Path = SSL_CERT_PATH,
    key_path: Path = SSL_KEY_PATH,
    ca_cert_path: Path = SSL_CA_CERT_PATH,
    ca_key_path: Path = SSL_CA_KEY_PATH,
) -> bool:
    """Ensures a 2-tier Local Root CA + SAN server leaf certificate covering localhost and LAN IP/hostname."""
    cert_path.parent.mkdir(parents=True, exist_ok=True)
    desired_dns, desired_ips = _desired_tls_sans()

    if _cert_matches_ca_and_sans(cert_path, key_path, ca_cert_path, desired_dns, desired_ips):
        return True

    try:
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

        _ensure_local_ca(ca_cert_path, ca_key_path)
        ca_cert = x509.load_pem_x509_certificate(ca_cert_path.read_bytes())
        ca_key = serialization.load_pem_private_key(ca_key_path.read_bytes(), password=None)

        leaf_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        cn = next(iter(get_local_lan_ips()), "localhost") if ALLOW_LAN_ACCESS else "localhost"
        subject = x509.Name([
            x509.NameAttribute(NameOID.COMMON_NAME, cn),
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "ULTRON Local"),
        ])
        san_entries = [x509.DNSName(d) for d in sorted(desired_dns)] + [
            x509.IPAddress(ipaddress.ip_address(ip)) for ip in sorted(desired_ips)
        ]

        now = datetime.datetime.now(datetime.timezone.utc)
        leaf_cert = (
            x509.CertificateBuilder()
            .subject_name(subject)
            .issuer_name(ca_cert.subject)
            .public_key(leaf_key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(minutes=5))
            .not_valid_after(now + datetime.timedelta(days=825))
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(
                x509.KeyUsage(
                    digital_signature=True,
                    key_encipherment=True,
                    content_commitment=False,
                    data_encipherment=False,
                    key_agreement=False,
                    key_cert_sign=False,
                    crl_sign=False,
                    encipher_only=False,
                    decipher_only=False,
                ),
                critical=True,
            )
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
            .add_extension(x509.SubjectAlternativeName(san_entries), critical=False)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False)
            .sign(ca_key, hashes.SHA256())
        )
        with open(key_path, "wb") as f:
            f.write(
                leaf_key.private_bytes(
                    encoding=serialization.Encoding.PEM,
                    format=serialization.PrivateFormat.TraditionalOpenSSL,
                    encryption_algorithm=serialization.NoEncryption(),
                )
            )
        os.chmod(key_path, 0o600)
        with open(cert_path, "wb") as f:
            f.write(leaf_cert.public_bytes(serialization.Encoding.PEM))
        print(f"[ULTRON] Issued CA-signed SAN TLS certificate ({len(desired_dns)} DNS, {len(desired_ips)} IP SANs)")
        return True
    except Exception as e:
        openssl_bin = shutil.which("openssl")
        if openssl_bin and not (cert_path.exists() and key_path.exists()):
            try:
                subprocess.run(
                    [
                        openssl_bin, "req", "-x509", "-newkey", "rsa:2048",
                        "-keyout", str(key_path), "-out", str(cert_path),
                        "-days", "825", "-nodes", "-subj", "/CN=localhost",
                    ],
                    check=True,
                    capture_output=True,
                )
                os.chmod(key_path, 0o600)
                return True
            except Exception as oe:
                print(f"[ULTRON] Warning: OpenSSL cert generation failed: {oe}")
        print(f"[ULTRON] Warning: TLS cert setup error ({e})")
        return cert_path.exists() and key_path.exists()


def get_local_ip() -> str:
    lan_ips = get_local_lan_ips()
    return lan_ips[0] if lan_ips else "127.0.0.1"


def get_lan_bind_targets() -> list[str]:
    """Determines exact HTTPS bind targets: localhost-only by default, or localhost + private LAN IP when enabled."""
    if not ALLOW_LAN_ACCESS:
        return ["127.0.0.1"]
    if LAN_BIND_HOST:
        try:
            ip_obj = ipaddress.ip_address(LAN_BIND_HOST)
            if ip_obj.is_private and not ip_obj.is_loopback:
                return ["127.0.0.1", LAN_BIND_HOST]
        except ValueError:
            pass
    lan_ips = get_local_lan_ips()
    if lan_ips:
        return ["127.0.0.1"] + lan_ips
    return ["127.0.0.1"]


def print_banner():
    lan_ips = get_local_lan_ips()
    local_ip = lan_ips[0] if lan_ips else "127.0.0.1"
    hostnames = get_local_hostnames()
    mdns_name = next((h for h in hostnames if h.endswith(".local")), f"{socket.gethostname().lower()}.local")
    bind_targets = get_lan_bind_targets()

    print("=" * 68)
    print("      ██╗   ██╗██╗  ████████╗██████╗  ██████╗ ███╗   ██╗")
    print("      ██║   ██║██║  ╚══██╔══╝██╔══██╗██╔═══██╗████╗  ██║")
    print("      ██║   ██║██║     ██║   ██████╔╝██║   ██║██╔██╗ ██║")
    print("      ██║   ██║██║     ██║   ██╔══██╗██║   ██║██║╚██╗██║")
    print("      ╚██████╔╝███████╗██║   ██║  ██║╚██████╔╝██║ ╚████║")
    print("       ╚═════╝ ╚══════╝╚═╝   ╚═╝  ╚═╝ ╚═════╝ ╚═╝  ╚═══╝")
    print("=" * 68)
    print(f"  Device:         {DEVICE_NAME}")
    print(f"  Companion:      {USER_NAME}")
    if ALLOW_LAN_ACCESS:
        print(f"  Bind Hosts:     {', '.join(bind_targets)} (LAN Enabled - Auth + HTTPS Enforced)")
        print(f"  [1] Local TLS:  https://localhost:{HTTPS_PORT}")
        print(f"  [2] LAN TLS:    https://{local_ip}:{HTTPS_PORT}  (or https://{mdns_name}:{HTTPS_PORT})")
        print(f"  [3] Plain HTTP: http://127.0.0.1:{HTTP_PORT} (Localhost-Only; never downgraded on LAN)")
        print(f"  [4] CA Trust:   {SSL_CA_CERT_PATH} (Install once on authorized LAN devices)")
    else:
        print(f"  Bind Host:      127.0.0.1 (Localhost-Only)")
        print(f"  [1] Secure TLS: https://localhost:{HTTPS_PORT}")
        print(f"  [2] Plain HTTP: http://127.0.0.1:{HTTP_PORT}")
    print("  Subsystems:     Vision (Camera 0), Activity Watcher, Brain, Speaker")
    print("=" * 68)
    print("\n[ULTRON] Starting servers...\n")


async def run_dual_servers():
    print_banner()

    servers = []

    # 1. Plain HTTP on port 8080 ALWAYS strictly bound to localhost (never exposed on LAN)
    http_config = uvicorn.Config(
        "server:app",
        host="127.0.0.1",
        port=HTTP_PORT,
        log_level="info",
        access_log=False
    )
    servers.append(uvicorn.Server(http_config).serve())

    # 2. Secure HTTPS on port 8443 (binds localhost + active LAN interface IPs when ALLOW_LAN_ACCESS=true)
    if SSL_ENABLED and ensure_tls_certificates(SSL_CERT_PATH, SSL_KEY_PATH, SSL_CA_CERT_PATH, SSL_CA_KEY_PATH):
        for bind_ip in get_lan_bind_targets():
            https_config = uvicorn.Config(
                "server:app",
                host=bind_ip,
                port=HTTPS_PORT,
                ssl_keyfile=str(SSL_KEY_PATH),
                ssl_certfile=str(SSL_CERT_PATH),
                log_level="info",
                access_log=False
            )
            servers.append(uvicorn.Server(https_config).serve())
    elif ALLOW_LAN_ACCESS:
        print("[ULTRON] CRITICAL: Refusing LAN binding without active TLS/HTTPS!")

    await asyncio.gather(*servers)


if __name__ == "__main__":
    try:
        asyncio.run(run_dual_servers())
    except KeyboardInterrupt:
        print("\n[ULTRON] Stopped by user.")
