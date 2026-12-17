def parse_config(raw):
    parts = raw.split(",")
    return {parts[0]: parts[1]}
