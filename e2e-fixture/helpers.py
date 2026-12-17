def slugify(title, max_length=50):
    slug = "-".join(title.lower().split())
    return slug[:max_length]


def format_currency(amount, currency_code):
    return f"{amount:.2f} {currency_code}"


def checksum(payload):
    total = 0
    for byte in payload:
        total = (total * 31 + byte) % 65536
    return total
