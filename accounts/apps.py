import sys
from django.apps import AppConfig
from django.db.models.signals import post_migrate


def _auto_bootstrap(sender, **kwargs):
    if 'test' in sys.argv:
        return
    from accounts.bootstrap import bootstrap_roles_and_admins
    bootstrap_roles_and_admins()


class AccountsConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'accounts'
    verbose_name = 'Accounts & Authentication'

    def ready(self) -> None:
        post_migrate.connect(_auto_bootstrap, sender=self)
