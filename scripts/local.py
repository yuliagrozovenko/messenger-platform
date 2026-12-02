"""Local-only development launcher. Never reads another project's configuration."""
import argparse
import asyncio
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
WORK = ROOT / "work"
PG = WORK / "postgres" / "pgsql" / "bin"
ENV_FILE = WORK / "dev-env.json"
MODULE_DIRS = ["apps/api", "apps/jobs", "packages/contracts/src", "packages/common/src",
               "apps/connector-max/src", "apps/connector-whatsapp/src"]
BILLING_ROLE_URLS = {"BILLING_FAKE_DATABASE_URL": "messenger_billing_fake",
                     "BILLING_INGRESS_DATABASE_URL": "messenger_billing_ingress"}
INBOX_ROLE_URLS = {"INBOX_MAINTENANCE_DATABASE_URL": "messenger_inbox_maintenance",
                  "INBOX_REALTIME_MAINTENANCE_DATABASE_URL": "messenger_inbox_realtime_maintenance"}


def run(args, **kwargs):
    return subprocess.run([str(x) for x in args], check=True, cwd=ROOT, **kwargs)


def environment():
    if not ENV_FILE.exists():
        raise SystemExit("First run: python scripts/local.py init")
    env = dict(os.environ)
    env.update(json.loads(ENV_FILE.read_text(encoding="utf-8")))
    env["PYTHONPATH"] = os.pathsep.join(str(ROOT / p) for p in MODULE_DIRS)
    return env


def local_mail_environment(env, role):
    """Small child whitelist; role credentials never cross mail boundaries."""
    if role not in ("identitymail", "invitationmail"):
        raise ValueError("unknown_local_mail_role")
    system = {"systemroot", "systemdrive", "windir", "comspec", "path", "pathext",
              "temp", "tmp", "userprofile", "localappdata", "pythonpath"}
    child = {name: value for name, value in env.items() if name.lower() in system}
    for name in ("APP_ENCRYPTION_KEY",):
        if name in env:
            child[name] = env[name]
    if role == "identitymail":
        if "IDENTITY_DATABASE_URL" in env:
            child["IDENTITY_DATABASE_URL"] = env["IDENTITY_DATABASE_URL"]
    else:
        for name in ("DATABASE_URL", "DATABASE_RUNTIME_ROLE", "WORKER_TENANT_IDS",
                     "WORKER_GROUP", "DEPLOYMENT_REGION"):
            if name in env:
                child[name] = env[name]
        if env.get("INBOX_FOLLOW_MAIL_ENABLED") == "1":
            child["INBOX_FOLLOW_MAIL_ENABLED"] = "1"
            if "PUBLIC_ORIGIN" in env:
                child["PUBLIC_ORIGIN"] = env["PUBLIC_ORIGIN"]
    child.update(APP_ENV="development", IDENTITY_MAIL_TRANSPORT="local", ALLOW_SMTP_IDENTITY_EMAIL="0",
                 DEVELOPMENT_MAIL_DIR=str(WORK / "mail"), DATABASE_POOL_SIZE="4", DATABASE_MAX_OVERFLOW="0")
    return child


def local_python_runtime(env):
    """Own the real Python process on Windows, not its venv redirector."""
    child = dict(env)
    executable = sys.executable
    if os.name == "nt":
        executable = sys._base_executable
        packages = Path(sys.prefix) / "Lib" / "site-packages"
        child["PYTHONPATH"] = str(packages) + os.pathsep + child.get("PYTHONPATH", "")
    return executable, child


def local_child_environment(env, role):
    """Database credential whitelist for API, message jobs and browser children."""
    if role not in ("api", "jobs", "console", "identitymail", "invitationmail"):
        raise ValueError("unknown_local_child_role")
    if role in ("identitymail", "invitationmail"):
        return local_mail_environment(env, role)
    child = dict(env)
    allowed = {"DATABASE_URL", *BILLING_ROLE_URLS, *INBOX_ROLE_URLS} if role == "jobs" else set()
    if role == "api":
        allowed = {"DATABASE_URL", "IDENTITY_DATABASE_URL", *BILLING_ROLE_URLS}
    for name in tuple(child):
        if "DATABASE" in name and name.endswith("_URL") and name not in allowed:
            child.pop(name)
    if role not in ("api", "jobs"):
        for name in ("BILLING_FAKE_ENABLED", "BILLING_MERCHANT_ID"):
            child.pop(name, None)
    if role != "api":
        child.pop("INBOX_STREAM_CURSOR_KEYS", None)
        for name in tuple(child):
            if name.upper() in {"MEDIA_UPLOADS_ENABLED", "MEDIA_KEY_RING_JSON", "MEDIA_RECOVERY_DOMAIN_ID",
                    "MEDIA_PROCESS_OWNER_ID", "MEDIA_PROCESS_OWNER_SECRET"}:
                child.pop(name, None)
    if role == "console":
        for name in ("APP_ENCRYPTION_KEY", "DATABASE_RUNTIME_ROLE", "DEVELOPMENT_MAIL_DIR"):
            child.pop(name, None)
    return child


async def provision_inbox_role(env):
    """Only the marked local cluster; the API never receives this capability."""
    for relative in MODULE_DIRS:
        local_path = str(ROOT / relative)
        if local_path not in sys.path:
            sys.path.insert(0, local_path)
    from sqlalchemy.engine import make_url
    saved = json.loads(ENV_FILE.read_text(encoding="utf-8"))
    admin_url = make_url(saved["DATABASE_ADMIN_URL"])
    if (admin_url.drivername, admin_url.host, admin_url.port, admin_url.database, admin_url.username) != (
            "postgresql+asyncpg", "127.0.0.1", 55432, "messenger_platform", "postgres"):
        raise RuntimeError("Inbox role provisioning refuses a different cluster")
    for variable, role in INBOX_ROLE_URLS.items():
        await provision_one_inbox_role(saved, admin_url, variable, role)


async def provision_one_inbox_role(saved, admin_url, variable, role):
    from sqlalchemy import text
    from sqlalchemy.engine import make_url
    from sqlalchemy.ext.asyncio import create_async_engine
    from sqlalchemy.exc import DBAPIError
    if saved.get(variable):
        role_url = make_url(saved[variable])
        if (role_url.drivername, role_url.host, role_url.port, role_url.database, role_url.username) != (
                "postgresql+asyncpg", "127.0.0.1", 55432, "messenger_platform", role):
            raise RuntimeError("Inbox role URL does not belong to the local cluster")
        return
    password = secrets.token_hex(32)
    engine = create_async_engine(admin_url, hide_parameters=True)
    try:
        async with engine.begin() as connection:
            safe = await connection.scalar(text("""SELECT NOT
                (rolsuper OR rolcreatedb OR rolcreaterole OR rolinherit OR rolbypassrls)
                AND NOT EXISTS (SELECT 1 FROM pg_auth_members WHERE member=pg_roles.oid)
                FROM pg_roles WHERE rolname=:role"""), {"role": role})
            if safe is not True:
                raise RuntimeError("Inbox role must be safely initialized by migration")
            await connection.execute(text(f"ALTER ROLE {role} LOGIN PASSWORD '{password}' "
                "NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS"))
    except DBAPIError:
        raise RuntimeError("inbox_role_provision_failed") from None
    finally:
        await engine.dispose()
    saved[variable] = admin_url.set(username=role, password=password).render_as_string(hide_password=False)
    ENV_FILE.write_text(json.dumps(saved, indent=2), encoding="utf-8")


async def provision_billing_roles(env):
    """Provision only this launcher's loopback cluster, after migration role setup."""
    for relative in MODULE_DIRS:
        local_path = str(ROOT / relative)
        if local_path not in sys.path:
            sys.path.insert(0, local_path)
    from uuid import UUID, uuid4
    from messenger_platform_api import billing_payment_models as pm
    from messenger_platform_api.billing_fake_provider import decrypt_merchant_secret, encrypt_merchant_secret
    from sqlalchemy import insert, select
    from sqlalchemy import text
    from sqlalchemy.engine import make_url
    from sqlalchemy.ext.asyncio import create_async_engine
    from sqlalchemy.exc import DBAPIError

    admin_url = make_url(env["DATABASE_ADMIN_URL"])
    if (admin_url.drivername != "postgresql+asyncpg" or admin_url.host != "127.0.0.1"
            or admin_url.port != 55432 or admin_url.database != "messenger_platform"
            or admin_url.username != "postgres"):
        raise RuntimeError("Billing role provisioning refuses a different cluster")
    saved = json.loads(ENV_FILE.read_text(encoding="utf-8"))
    missing = []
    for variable, role in BILLING_ROLE_URLS.items():
        if saved.get(variable):
            role_url = make_url(saved[variable])
            if (role_url.drivername, role_url.host, role_url.port, role_url.database, role_url.username) != (
                    "postgresql+asyncpg", "127.0.0.1", 55432, "messenger_platform", role):
                raise RuntimeError("Billing role URL does not belong to the local cluster")
        else:
            missing.append((variable, role, secrets.token_hex(32)))
    engine = create_async_engine(admin_url, hide_parameters=True)
    try:
        async with engine.begin() as connection:
            for _, role, password in missing:
                safe = await connection.scalar(text("""SELECT NOT
                    (rolsuper OR rolcreatedb OR rolcreaterole OR rolinherit OR rolbypassrls)
                    AND NOT EXISTS (SELECT 1 FROM pg_auth_members WHERE member=pg_roles.oid)
                    FROM pg_roles WHERE rolname=:role"""), {"role": role})
                if safe is not True:
                    raise RuntimeError("Billing roles must be safely initialized by migration")
                # Fixed role identifiers and generated hex; no user SQL or credential output.
                await connection.execute(text(f"ALTER ROLE {role} LOGIN PASSWORD '{password}' "
                    "NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS"))
            merchant_query = select(pm.merchants).where(pm.merchants.c.code == "local-development")
            if saved.get("BILLING_MERCHANT_ID"):
                merchant_query = select(pm.merchants).where(pm.merchants.c.id == UUID(saved["BILLING_MERCHANT_ID"]))
            merchant = (await connection.execute(merchant_query)).mappings().first()
            if merchant is None:
                if saved.get("BILLING_MERCHANT_ID"):
                    raise RuntimeError("Configured local billing merchant is missing")
                merchant_id = uuid4()
                await connection.execute(insert(pm.merchants).values(id=merchant_id, provider="fake",
                    code="local-development", key_version=1,
                    secret_ciphertext=encrypt_merchant_secret(secrets.token_hex(32), merchant_id, 1,
                        saved["APP_ENCRYPTION_KEY"])))
            else:
                if merchant["provider"] != "fake" or not merchant["synthetic"] or merchant["revoked_at"] is not None:
                    raise RuntimeError("Configured local billing merchant is not active synthetic truth")
                decrypt_merchant_secret(merchant, saved["APP_ENCRYPTION_KEY"])
                merchant_id = merchant["id"]
    except DBAPIError:
        # Role SQL contains generated password literals; never echo its SQL or
        # chained driver exception if provisioning fails.
        raise RuntimeError("billing_role_provision_failed") from None
    finally:
        await engine.dispose()
    for variable, role, password in missing:
        saved[variable] = admin_url.set(username=role, password=password).render_as_string(hide_password=False)
    saved["BILLING_MERCHANT_ID"] = str(merchant_id)
    saved.setdefault("BILLING_FAKE_ENABLED", "0")
    ENV_FILE.write_text(json.dumps(saved, indent=2), encoding="utf-8")


async def database_setup(admin_password, runtime_password):
    import asyncpg
    c = await asyncpg.connect(host="127.0.0.1", port=55432, user="postgres",
                              password=admin_password, database="postgres")
    try:
        # Password is generated hex, never user-provided SQL. No credential output.
        await c.execute(f"CREATE ROLE messenger_runtime LOGIN PASSWORD '{runtime_password}' "
                        "NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS")
        await c.execute("CREATE DATABASE messenger_platform")
        await c.execute("CREATE DATABASE messenger_platform_test")
    finally:
        await c.close()


def pg_start():
    data = WORK / "pgdata"
    if not data.exists():
        raise SystemExit("Local cluster is not initialized")
    status = subprocess.run([str(PG / "pg_ctl.exe"), "-D", str(data), "status"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if status.returncode == 0:
        return
    run([PG / "pg_ctl.exe", "-D", data, "-l", WORK / "postgres.log", "-w", "start"])


def configure_postgres_logging():
    # Only this project's own portable cluster; never alters machine-wide PostgreSQL.
    data = WORK / "pgdata"
    settings = ("log_statement='none'\nlog_min_error_statement='panic'\n"
                "log_error_verbosity='terse'\nlog_parameter_max_length=0\n"
                "log_parameter_max_length_on_error=0\nlog_min_duration_statement=-1\n")
    target = data / 'messenger_logging.conf'
    target.write_text(settings, encoding='utf-8')
    config = data / 'postgresql.conf'
    directive = "include_if_exists='messenger_logging.conf'"
    if directive not in config.read_text(encoding='utf-8'):
        with config.open('a', encoding='utf-8') as output:
            output.write('\n' + directive + '\n')
    run([PG / 'pg_ctl.exe', '-D', data, 'reload'], stdout=subprocess.DEVNULL)


def init():
    if os.name != "nt":
        raise SystemExit("Portable launcher is for Windows; elsewhere use Docker Compose.")
    if not (PG / "initdb.exe").exists():
        raise SystemExit("Extract the verified EDB portable binaries into work/postgres first; see README.")
    WORK.mkdir(exist_ok=True)
    if not ENV_FILE.exists():
        if (WORK / "pgdata").exists():
            raise SystemExit("Existing cluster without config; refusing to overwrite it.")
        from cryptography.fernet import Fernet
        admin_password, runtime_password = secrets.token_hex(32), secrets.token_hex(32)
        pwfile = WORK / "initdb-password"
        pwfile.write_text(admin_password, encoding="utf-8")
        try:
            run([PG / "initdb.exe", "-D", WORK / "pgdata", "-U", "postgres", "--auth=scram-sha-256",
                 "--pwfile", pwfile, "--encoding=UTF8", "--locale=C"])
        finally:
            pwfile.unlink(missing_ok=True)
        with (WORK / "pgdata" / "postgresql.conf").open("a", encoding="utf-8") as f:
            f.write("\nlisten_addresses='127.0.0.1'\nport=55432\nmax_connections=60\n")
        pg_start()
        asyncio.run(database_setup(admin_password, runtime_password))
        env = {
            "DATABASE_ADMIN_URL": f"postgresql+asyncpg://postgres:{admin_password}@127.0.0.1:55432/messenger_platform",
            "DATABASE_URL": f"postgresql+asyncpg://messenger_runtime:{runtime_password}@127.0.0.1:55432/messenger_platform",
            "DATABASE_RUNTIME_ROLE": "messenger_runtime", "APP_ENV": "development",
            "ALLOW_LOOPBACK_WEBHOOKS": "1", "APP_ENCRYPTION_KEY": Fernet.generate_key().decode(),
        }
        ENV_FILE.write_text(json.dumps(env, indent=2), encoding="utf-8")
        # Inherit no broad permissions: current user and SYSTEM can access the workspace secrets.
        identity = subprocess.check_output(["whoami"], text=True).strip()
        run(["icacls", WORK, "/inheritance:r", "/grant:r", f"{identity}:(OI)(CI)F", "SYSTEM:(OI)(CI)F"], stdout=subprocess.DEVNULL)
    else:
        pg_start()
    configure_postgres_logging()
    env = environment()
    run([sys.executable, "-m", "messenger_platform_api.migrate"], env=env)
    if not env.get("IDENTITY_DATABASE_URL"):
        identity_password=secrets.token_hex(32)
        async def provision_identity():
            from sqlalchemy.ext.asyncio import create_async_engine
            from sqlalchemy import text
            engine=create_async_engine(env["DATABASE_ADMIN_URL"],hide_parameters=True)
            async with engine.begin() as connection:
                await connection.execute(text(f"ALTER ROLE messenger_identity LOGIN PASSWORD '{identity_password}' NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS"))
            await engine.dispose()
        asyncio.run(provision_identity())
        saved=json.loads(ENV_FILE.read_text(encoding="utf-8"))
        saved["IDENTITY_DATABASE_URL"]=f"postgresql+asyncpg://messenger_identity:{identity_password}@127.0.0.1:55432/messenger_platform"
        saved["DEVELOPMENT_MAIL_DIR"]=str(WORK/"mail")
        saved["PUBLIC_ORIGIN"]="http://127.0.0.1:5173"
        ENV_FILE.write_text(json.dumps(saved,indent=2),encoding="utf-8")
        env=environment()
    asyncio.run(provision_billing_roles(env))
    asyncio.run(provision_inbox_role(env))
    env = environment()
    for name in ("alpha", "beta"):
        output = WORK / f"demo-{name}.json"
        if not output.exists():
            run([sys.executable, "-m", "messenger_platform_api.bootstrap", "--name", f"{name.title()} Sandbox", "--output", output], env=env)
    print("Local setup complete. Synthetic credentials: work/demo-alpha.json and work/demo-beta.json (never commit).")


def serve(*, fake_billing=False):
    pg_start()
    env = environment()
    # This local financial simulator requires an explicit launcher argument.
    env["BILLING_FAKE_ENABLED"] = "1" if fake_billing else "0"
    env["WORKER_TENANT_IDS"] = ",".join(
        json.loads((WORK / f"demo-{name}.json").read_text(encoding="utf-8"))["tenant_id"]
        for name in ("alpha", "beta")
    )
    env.pop("DATABASE_ADMIN_URL", None)
    # `up` is a synthetic local launcher, even when the parent shell contains
    # production SMTP settings. No child receives a SMTP password or host.
    for name in list(env):
        if name.startswith("IDENTITY_SMTP_"):
            env.pop(name)
    env.update(IDENTITY_MAIL_TRANSPORT="local", ALLOW_SMTP_IDENTITY_EMAIL="0",
               DEVELOPMENT_MAIL_DIR=str(WORK / "mail"))
    node = shutil.which("node")
    vite = ROOT / "apps/console/node_modules/vite/bin/vite.js"
    if not node or not vite.is_file():
        raise SystemExit("Node.js and installed console dependencies are required")
    python_executable, python_env = local_python_runtime(env)
    children, logs = [], []
    commands = [
        ("api", [python_executable, "-m", "uvicorn", "messenger_platform_api.main:app", "--host", "127.0.0.1", "--port", "8000", "--no-access-log"], ROOT),
        ("jobs", [python_executable, "-m", "messenger_platform_jobs"], ROOT),
        ("identitymail", [python_executable, "-m", "messenger_platform_jobs.identity_mail_worker"], ROOT),
        ("invitationmail", [python_executable, "-m", "messenger_platform_jobs.invitation_mail_worker"], ROOT),
        ("console", [node, str(vite), "--host", "127.0.0.1"], ROOT / "apps/console"),
    ]
    try:
        for name, command, cwd in commands:
            log = (WORK / f"{name}.log").open("a", encoding="utf-8")
            logs.append(log)
            child_env = local_child_environment(env if name == "console" else python_env, name)
            if name in ("api", "jobs"):
                # The portable cluster has 60 slots. API runtime/identity and
                # jobs runtime use 3*6; fake/ingress use 2*4, maintenance 2+2,
                # Inbox feed4 and mail workers2+4: at most40 total.
                # Restrict `up` only; production, exec and test budgets remain
                # caller-controlled, and child credential whitelists stay intact.
                child_env.update(DATABASE_POOL_SIZE="6", DATABASE_MAX_OVERFLOW="0")
            children.append(subprocess.Popen(command, cwd=cwd, env=child_env, stdout=log, stderr=log,
                                             creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0))
        print("Console: http://127.0.0.1:5173 | API docs: http://127.0.0.1:8000/docs")
        print("Synthetic only. Read API key locally from work/demo-alpha.json. Ctrl+C stops app processes.", flush=True)
        import time
        while all(child.poll() is None for child in children):
            time.sleep(1)
        raise SystemExit("A local process exited; inspect work/*.log")
    except KeyboardInterrupt:
        pass
    finally:
        for child in children:
            if child.poll() is None:
                child.terminate()
        for child in children:
            try:
                child.wait(timeout=10)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=10)
        for log in logs:
            log.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["init", "up", "test", "migrate", "pg-stop", "exec"])
    parser.add_argument("args", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    if args.command == "init":
        init()
    elif args.command == "up":
        if args.args not in ([], ["--fake-billing"]):
            parser.error("up accepts only the optional --fake-billing flag")
        serve(fake_billing=bool(args.args))
    elif args.command == "pg-stop":
        run([PG / "pg_ctl.exe", "-D", WORK / "pgdata", "-m", "fast", "-w", "stop"])
    else:
        env = environment()
        if args.command == "test":
            env["APP_ENV"] = "test"
            for k in ("DATABASE_URL", "DATABASE_ADMIN_URL", "IDENTITY_DATABASE_URL", *BILLING_ROLE_URLS, *INBOX_ROLE_URLS):
                if k in env:
                    env[k] = env[k].rsplit("/", 1)[0] + "/messenger_platform_test"
            env["TEST_DATABASE_URL"] = env["DATABASE_URL"]
            env["TEST_DATABASE_ADMIN_URL"] = env["DATABASE_ADMIN_URL"]
            if "IDENTITY_DATABASE_URL" in env:
                env["TEST_IDENTITY_DATABASE_URL"]=env["IDENTITY_DATABASE_URL"]
            for variable in BILLING_ROLE_URLS:
                if variable in env:
                    env["TEST_" + variable] = env[variable]
            run([sys.executable, "-m", "messenger_platform_api.migrate"], env=env)
            asyncio.run(provision_inbox_role(env))
            for variable in INBOX_ROLE_URLS:
                saved_inbox_url = environment()[variable].rsplit("/", 1)[0] + "/messenger_platform_test"
                env[variable] = saved_inbox_url
                env["TEST_" + variable] = saved_inbox_url
            run([sys.executable, "-m", "pytest", *args.args], env=env)
        elif args.command == "migrate":
            run([sys.executable, "-m", "messenger_platform_api.migrate"], env=env)
            asyncio.run(provision_inbox_role(env))
        else:
            run([sys.executable, *args.args], env=env)


if __name__ == "__main__":
    main()
