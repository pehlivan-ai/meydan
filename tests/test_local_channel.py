import asyncio
import io

import pytest

from meydan.channels.base import Choice, Outbound
from meydan.channels.local import (
    PREFIX,
    LocalChannel,
    LocalChannelError,
    refuse_in_production,
    render,
)


def test_it_prints_what_would_go_out_and_answers_with_its_own_id():
    out = io.StringIO()
    ch = LocalChannel(out=out)
    sent = asyncio.run(ch.send("111", "+905550000000", Outbound(kind="text", text="Merhaba")))
    assert sent.startswith(PREFIX)
    assert "111 -> +905550000000: Merhaba" in out.getvalue()


def test_a_sign_in_code_is_readable_in_the_terminal():
    msg = Outbound.code_message("signin_code", "tr", "123456")
    assert render(msg) == "[template signin_code] code 123456"


def test_choices_and_links_read_as_one_line():
    q = Outbound(kind="choices", body="Hangisi?", choices=(Choice("a", "A"), Choice("b", "B")))
    assert render(q) == "Hangisi? [A | B]"


def test_it_refuses_next_to_a_real_credential():
    refuse_in_production(credential="")
    refuse_in_production(credential=None)
    with pytest.raises(LocalChannelError):
        refuse_in_production(credential="EAAG...")
