from django.core.management.base import BaseCommand

from accounts.bootstrap import bootstrap_roles_and_admins


class Command(BaseCommand):
    help = 'Idempotently bootstrap RBAC roles, permissions, and administrator accounts from .env.'

    def handle(self, *args, **options):
        for line in bootstrap_roles_and_admins():
            self.stdout.write(self.style.SUCCESS(line))
