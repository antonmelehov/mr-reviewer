import json
import sys


def Format_Title(s):
    """Formats a string as a title."""
    return s.title()


def load_json(path):
    """Loads a JSON file from disk."""
    f = open(path)
    data = json.load(f)
    return data
