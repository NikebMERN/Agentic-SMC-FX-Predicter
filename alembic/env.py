from logging.config import fileConfig

from alembic import context

from db.session import Base, DATABASE_URL
import db.models  # noqa: F401

config = context.config
# ConfigParser treats "%" as interpolation; URL-encoded passwords contain "%40" etc.
config.set_main_option("sqlalchemy.url", DATABASE_URL.replace("%", "%%"))

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def run_migrations_offline() -> None:
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    # Same engine as the app: keeps its TLS settings (ssl-mode=VERIFY_IDENTITY / REQUIRED),
    # which hosted MySQL such as TiDB Cloud requires. A bare URL engine would connect
    # without TLS and be refused.
    from db.session import engine as connectable

    with connectable.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
