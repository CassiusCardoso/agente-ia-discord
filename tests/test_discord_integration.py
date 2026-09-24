import pytest
from src.bot.discord_client import (
    clean_discord_message,
    split_discord_response,
    build_discord_bot
)


def test_clean_discord_message_removes_mentions():
    bot_id = 9876543210
    raw = f"<@{bot_id}> Qual o status da issue LORENA-101?"
    cleaned = clean_discord_message(raw, bot_id)
    assert cleaned == "Qual o status da issue LORENA-101?"

    # Menção com ponto de exclamação (<@!ID>)
    raw_nick = f"<@!{bot_id}> Quantos dias de home office?"
    cleaned_nick = clean_discord_message(raw_nick, bot_id)
    assert cleaned_nick == "Quantos dias de home office?"


def test_clean_discord_message_empty():
    bot_id = 9876543210
    raw = f"<@{bot_id}>"
    cleaned = clean_discord_message(raw, bot_id)
    assert cleaned == ""


def test_split_discord_response_short_message():
    text = "Esta é uma resposta curta e direta."
    chunks = split_discord_response(text, max_chars=1900)
    assert len(chunks) == 1
    assert chunks[0] == text


def test_split_discord_response_long_message():
    # Cria texto com 3000 caracteres (excede os 1900)
    line = "Linha informativa sobre processo corporativo e regras de suporte.\n"
    long_text = line * 50
    assert len(long_text) > 2000

    chunks = split_discord_response(long_text, max_chars=1900)
    assert len(chunks) > 1
    for chunk in chunks:
        assert len(chunk) <= 1900
    
    # Valida que o conteúdo concatenado contém todas as linhas
    reconstructed = "".join(chunks)
    assert len(reconstructed) == len(long_text)


def test_bot_intents_configured():
    bot = build_discord_bot()
    assert bot.intents.message_content is True
