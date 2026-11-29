"""Shared task title normalization."""


def title_case(value: str) -> str:
    value = value.strip()
    for index, letter in enumerate(value):
        if letter.isalpha():
            return value[:index] + letter.upper() + value[index + 1:]
    return value
