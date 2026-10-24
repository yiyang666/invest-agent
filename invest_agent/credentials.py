"""Reviewed market-token stores: active private SQLite and legacy Keychain."""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import pwd
import sqlite3
import stat
import subprocess
import sys


SECURITY_ITEM_NOT_FOUND_EXIT = 44
SECURITY_INTERACTION_NOT_ALLOWED_EXIT = 36


@dataclass(frozen=True)
class IntegrationCredentialSpec:
    provider: str
    label: str
    endpoint: str
    service: str
    environment_variable: str


INTEGRATION_SPECS = {
    spec.provider: spec for spec in (
        IntegrationCredentialSpec(
            "guchacha", "股叉叉 MCP", "https://guchacha.com/mcp",
            "invest-agent-guchacha-mcp", "GUCHACHA_MCP_TOKEN",
        ),
        IntegrationCredentialSpec(
            "jin10", "金十 MCP", "https://mcp.jin10.com/mcp",
            "invest-agent-jin10-mcp", "JIN10_MCP_TOKEN",
        ),
    )
}


class CredentialStoreError(RuntimeError):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class KeychainCredentialStore:
    """Store secrets through Keychain without exposing them in process arguments."""

    def __init__(self, account: str | None = None):
        self.account = account or pwd.getpwuid(os.getuid()).pw_name
        if sys.platform != "darwin":
            raise CredentialStoreError("keychain_unavailable")

    def configured(self, provider: str) -> bool:
        spec = INTEGRATION_SPECS[provider]
        try:
            result = subprocess.run(
                [
                    "/usr/bin/security", "find-generic-password",
                    "-a", self.account, "-s", spec.service, "-w",
                ],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                timeout=10, check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            raise CredentialStoreError("keychain_error") from error
        if result.returncode == 0:
            return True
        if result.returncode == SECURITY_ITEM_NOT_FOUND_EXIT:
            return False
        if result.returncode == SECURITY_INTERACTION_NOT_ALLOWED_EXIT:
            raise CredentialStoreError("keychain_locked")
        raise CredentialStoreError("keychain_error")

    def stored(self, provider: str) -> bool:
        """Check item metadata without requesting or exposing its secret value."""
        spec = INTEGRATION_SPECS[provider]
        try:
            result = subprocess.run(
                ["/usr/bin/security", "find-generic-password", "-a", self.account, "-s", spec.service],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                timeout=10, check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            raise CredentialStoreError("keychain_error") from error
        if result.returncode == 0:
            return True
        if result.returncode == SECURITY_ITEM_NOT_FOUND_EXIT:
            return False
        raise CredentialStoreError("keychain_error")

    def set(self, provider: str, secret: str) -> None:
        spec = INTEGRATION_SPECS[provider]
        # `security -i` reads the command on stdin. Hex encoding keeps the command
        # parser deterministic while the original token never appears in argv.
        command = (
            f"add-generic-password -U -a {self.account} -s {spec.service} "
            f"-l {spec.service} -X {secret.encode('utf-8').hex()}\n"
        )
        try:
            result = subprocess.run(
                ["/usr/bin/security", "-i"], input=command, text=True,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                timeout=15, check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            raise CredentialStoreError("keychain_error") from error
        finally:
            command = None
        if result.returncode == SECURITY_INTERACTION_NOT_ALLOWED_EXIT:
            raise CredentialStoreError("keychain_locked")
        if result.returncode != 0:
            raise CredentialStoreError("keychain_error")


class ProjectCredentialStore:
    """Owner-only local store for the two reviewed market-data tokens."""

    def __init__(self, root: Path):
        self.path = Path(root) / "data/private/market_credentials.sqlite3"

    def _check_directory(self, *, create: bool) -> bool:
        directory = self.path.parent
        if create:
            directory.mkdir(parents=True, mode=0o700, exist_ok=True)
        if not directory.exists():
            return False
        info = directory.stat()
        if info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise CredentialStoreError("credential_store_permissions")
        return True

    def _check_file(self) -> bool:
        if not self.path.exists() and not self.path.is_symlink():
            return False
        info = self.path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise CredentialStoreError("credential_store_permissions")
        return True

    def _connect(self, *, create: bool = False) -> sqlite3.Connection | None:
        if not self._check_directory(create=create):
            return None
        if not self._check_file():
            if not create:
                return None
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            except FileExistsError:
                self._check_file()
            else:
                os.close(fd)
        connection = None
        try:
            connection = sqlite3.connect(self.path, timeout=10)
            if create:
                connection.execute("CREATE TABLE IF NOT EXISTS market_credentials (provider TEXT PRIMARY KEY, token TEXT NOT NULL)")
            return connection
        except sqlite3.Error as error:
            if connection is not None:
                connection.close()
            raise CredentialStoreError("credential_store_error") from error

    def configured(self, provider: str) -> bool:
        if provider not in INTEGRATION_SPECS:
            raise ValueError("unsupported provider")
        connection = self._connect()
        if connection is None:
            return False
        try:
            row = connection.execute("SELECT 1 FROM market_credentials WHERE provider = ?", (provider,)).fetchone()
            return row is not None
        except sqlite3.Error as error:
            raise CredentialStoreError("credential_store_error") from error
        finally:
            connection.close()

    def stored(self, provider: str) -> bool:
        return self.configured(provider)

    def get(self, provider: str) -> str | None:
        if provider not in INTEGRATION_SPECS:
            raise ValueError("unsupported provider")
        connection = self._connect()
        if connection is None:
            return None
        try:
            row = connection.execute("SELECT token FROM market_credentials WHERE provider = ?", (provider,)).fetchone()
            return row[0] if row else None
        except sqlite3.Error as error:
            raise CredentialStoreError("credential_store_error") from error
        finally:
            connection.close()

    def set(self, provider: str, secret: str) -> None:
        if provider not in INTEGRATION_SPECS:
            raise ValueError("unsupported provider")
        connection = self._connect(create=True)
        try:
            with connection:
                connection.execute(
                    "INSERT INTO market_credentials(provider, token) VALUES (?, ?) "
                    "ON CONFLICT(provider) DO UPDATE SET token=excluded.token",
                    (provider, secret),
                )
        except sqlite3.Error as error:
            raise CredentialStoreError("credential_store_error") from error
        finally:
            connection.close()


def integration_status(store: KeychainCredentialStore | ProjectCredentialStore) -> list[dict[str, object]]:
    result = []
    for spec in INTEGRATION_SPECS.values():
        environment_configured = bool(os.environ.get(spec.environment_variable))
        state = "configured" if environment_configured else "missing"
        stored = False
        if not environment_configured:
            try:
                state = "configured" if store.configured(spec.provider) else "missing"
                stored = state == "configured"
            except CredentialStoreError as error:
                state = error.code
                if state == "keychain_locked" and hasattr(store, "stored"):
                    try:
                        stored = store.stored(spec.provider)
                    except CredentialStoreError:
                        pass
        result.append({
            "provider": spec.provider,
            "label": spec.label,
            "endpoint": spec.endpoint,
            "configured": state == "configured",
            "stored": stored,
            "state": state,
            "storage": "当前服务环境变量" if environment_configured else (
                "项目私有数据库" if isinstance(store, ProjectCredentialStore) else "macOS 钥匙串"
            ),
        })
    return result
