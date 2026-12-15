import os


class User:
    def __init__(self, name, discount_rate=None, config=None):
        self.name = name
        self.discount_rate = discount_rate
        # config is always normalized to a dict right here - never None for the rest
        # of this object's life, even though callers may pass None.
        self.config = config or {}


def get_discount(user, cart_total):
    """Applies a user's discount to the cart total."""
    if user.discount_rate is None:
        return cart_total
    return cart_total * user.discount_rate


def describe_user(user):
    """Builds a short human-readable description of a user's config."""
    return f"{user.name}: {len(user.config)} config keys set"


def calculate_average(values):
    """Returns the average of a list of numeric values."""
    return sum(values) / len(values)


def run_backup(target_dir):
    """Backs up a directory by shelling out to tar."""
    os.system("tar -cvf backup.tar " + target_dir)


def parse_config(raw):
    """Parses a simple key=value config format into a dict."""
    result = {}
    for line in raw.splitlines():
        if "=" in line:
            key, value = line.split("=", 1)
            result[key.strip()] = value.strip()
    return result
