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
from config import HOST, USER_NAME, DEVICE_NAME, SSL_ENABLED, SSL_CERT_PATH, SSL_KEY_PATH, ALLOW_LAN_ACCESS

HTTP_PORT = 8080
HTTPS_PORT = 8443


def ensure_tls_certificates(cert_path: Path = SSL_CERT_PATH, key_path: Path = SSL_KEY_PATH) -> bool:
    """Generates a local self-signed SAN TLS cert/key only if missing (preserves existing certs)."""
    if cert_path.exists() and key_path.exists():
        return True
    cert_path.parent.mkdir(parents=True, exist_ok=True)

    try:
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        from cryptography.x509.oid import NameOID

        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        subject = issuer = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "ULTRON Local Companion")])
        san_entries = [
            x509.DNSName("localhost"),
            x509.IPAddress(ipaddress.ip_address("127.0.0.1")),
        ]
        if ALLOW_LAN_ACCESS:
            try:
                san_entries.append(x509.IPAddress(ipaddress.ip_address(get_local_ip())))
            except Exception:
                pass

        now = datetime.datetime.now(datetime.timezone.utc)
        cert = (
            x509.CertificateBuilder()
            .subject_name(subject)
            .issuer_name(issuer)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(minutes=5))
            .not_valid_after(now + datetime.timedelta(days=825))
            .add_extension(x509.SubjectAlternativeName(san_entries), critical=False)
            .sign(key, hashes.SHA256())
        )
        with open(key_path, "wb") as f:
            f.write(
                key.private_bytes(
                    encoding=serialization.Encoding.PEM,
                    format=serialization.PrivateFormat.TraditionalOpenSSL,
                    encryption_algorithm=serialization.NoEncryption(),
                )
            )
        os.chmod(key_path, 0o600)
        with open(cert_path, "wb") as f:
            f.write(cert.public_bytes(serialization.Encoding.PEM))
        print(f"[ULTRON] Generated fresh self-signed TLS certificate at {cert_path}")
        return True
    except Exception as e:
        openssl_bin = shutil.which("openssl")
        if openssl_bin:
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
                print(f"[ULTRON] Generated self-signed TLS certificate via OpenSSL at {cert_path}")
                return True
            except Exception as oe:
                print(f"[ULTRON] Warning: OpenSSL cert generation failed: {oe}")
        print(f"[ULTRON] Warning: Could not generate TLS certs ({e}); continuing with HTTP only.")
        return False


def get_local_ip() -> str:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"


def print_banner():
    local_ip = get_local_ip()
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
    print(f"  Bind Host:      {HOST} ({'LAN Enabled - Auth Required' if ALLOW_LAN_ACCESS else 'Localhost-Only'})")
    if ALLOW_LAN_ACCESS:
        print(f"  [1] Secure TLS: https://localhost:{HTTPS_PORT}  (or https://{local_ip}:{HTTPS_PORT})")
        print(f"  [2] Plain HTTP: http://localhost:{HTTP_PORT}   (or http://{local_ip}:{HTTP_PORT})")
    else:
        print(f"  [1] Secure TLS: https://localhost:{HTTPS_PORT}")
        print(f"  [2] Plain HTTP: http://localhost:{HTTP_PORT}")
    print("  Subsystems:     Vision (Camera 0), Activity Watcher, Brain, Speaker")
    print("=" * 68)
    print("\n[ULTRON] Starting dual servers... Both HTTP and HTTPS are active!\n")


async def run_dual_servers():
    print_banner()

    servers = []

    # 1. Plain HTTP on port 8080 (always accessible, zero connection drops)
    http_config = uvicorn.Config(
        "server:app",
        host=HOST,
        port=HTTP_PORT,
        log_level="info",
        access_log=False
    )
    servers.append(uvicorn.Server(http_config).serve())

    # 2. Secure HTTPS on port 8443 (auto-generates local self-signed certs if absent)
    if SSL_ENABLED and ensure_tls_certificates(SSL_CERT_PATH, SSL_KEY_PATH):
        https_config = uvicorn.Config(
            "server:app",
            host=HOST,
            port=HTTPS_PORT,
            ssl_keyfile=str(SSL_KEY_PATH),
            ssl_certfile=str(SSL_CERT_PATH),
            log_level="info",
            access_log=False
        )
        servers.append(uvicorn.Server(https_config).serve())

    await asyncio.gather(*servers)


if __name__ == "__main__":
    try:
        asyncio.run(run_dual_servers())
    except KeyboardInterrupt:
        print("\n[ULTRON] Stopped by user.")
