"""Keep help and version checks independent of model loading and the inbox."""

import argparse

from backend import __version__


def cli():
    parser = argparse.ArgumentParser(prog="scribe", description="Start the local Scribe service.")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.parse_args()

    from backend.main import cli as serve

    serve()
