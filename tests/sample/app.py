import json
import logging
import requests

logger = logging.getLogger(__name__)


def fetch(url):
    return requests.get(url)           # network, no log in this function


def parse(s):
    try:
        return json.loads(s)
    except ValueError:
        pass                            # swallowed


def good(url):
    try:
        r = requests.get(url)
    except Exception as e:
        logger.exception("fail %s", e)
        raise
    return r


def caller():
    logger.info("start")
    return fetch("x")
