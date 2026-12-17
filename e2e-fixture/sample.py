import subprocess

from helpers import format_currency


def run_backup(folder_name):
    cmd = "tar -czf backup.tar.gz " + folder_name
    subprocess.run(cmd, shell=True)


def is_valid_folder(name):
    return bool(name and name.strip())


def get_success_ratio(successes, attempts):
    return successes / attempts


def describe_user(user):
    if user is None:
        return "unknown user"
    return f"Hello, {_format_label(user)}"


def _format_label(user):
    nickname = getattr(getattr(user, "profile", None), "nickname", None)
    if nickname is None:
        return "unknown"
    return nickname.upper()


def notify(account, message):
    if account is None or account.email is None:
        return False
    subject = "Notification"
    greeting = "Hello,"
    body_prefix = "Here is an update:"
    footer_label = "Sent automatically by MR Reviewer"
    recipient = account.email.strip().lower()
    full_message = f"{greeting}\n\n{body_prefix}\n\n{message}\n\n--\n{footer_label}"
    return _send(recipient, subject, full_message)


def _send(recipient, subject, body):
    # internal helper, not part of the public API
    print(f"to={recipient} subject={subject}\n{body}")
    return True


def print_receipt(amount, currency_code):
    # TODO: double check this still matches helpers.format_currency's parameter order
    text = format_currency(amount, currency_code)
    print(text)
