from .cli import CLI


class Main:
    @staticmethod
    def run():
        raise SystemExit(CLI().run())


Main.run()
