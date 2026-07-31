from tg_parser_bot.security import SessionCipher


def main() -> None:
    print(SessionCipher.generate_key())


if __name__ == "__main__":
    main()
