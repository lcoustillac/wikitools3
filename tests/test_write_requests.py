import io
from unittest.mock import Mock

import pytest

from wikitools3 import api, wiki


def response(raw):
    result = io.BytesIO(raw)
    result.info = lambda: {}
    result.seek = Mock(side_effect=OSError("Response is not seekable"))
    return result


@pytest.fixture
def site(monkeypatch):
    monkeypatch.setattr(wiki.Wiki, "setSiteinfo", Mock())
    return wiki.Wiki()


@pytest.fixture
def sleep(monkeypatch):
    sleep = Mock()
    monkeypatch.setattr(api.time, "sleep", sleep)
    return sleep


@pytest.mark.parametrize("raw", [
    b"", b"{}", b"[]", b"null", b"false", b"0", b'""', b'[{"edit": {}}]',
    b"<html>error</html>", b'{"edit":', b"\xff",
])
def test_write_not_retried(site, sleep, raw):
    req = api.APIRequest(site, {"action": "edit", "appendtext": "example"}, write=True)
    req.opener.open = Mock(side_effect=[response(raw), response(b'{"edit":{"result":"Success"}}')])
    with pytest.raises(api.AmbiguousWriteError, match="check whether the action succeeded"):
        req.query(False)
    assert req.opener.open.call_count == 1
    sleep.assert_not_called()


def test_write_body_read_failure_not_retried(site, sleep):
    req = api.APIRequest(site, {"action": "edit"}, write=True)
    failed_response = response(b"")
    failed_response.read = Mock(side_effect=OSError("Connection lost"))
    req.opener.open = Mock(side_effect=[failed_response, response(b'{"edit":{"result":"Success"}}')])
    with pytest.raises(OSError, match="Connection lost"):
        req.query(False)
    assert req.opener.open.call_count == 1
    sleep.assert_not_called()


@pytest.mark.parametrize("raw, expected, result_type", [
    (b"{}", {}, api.APIResult), (b"[]", [], api.APIListResult),
])
@pytest.mark.parametrize("generator", [False, True])
def test_empty_read_response(site, sleep, raw, expected, result_type, generator):
    req = api.APIRequest(site, {"action": "query", "assert": "user"})
    req.opener.open = Mock(side_effect=[response(raw)])
    result = list(req.queryGen())[0] if generator else req.query(False)
    assert result == expected
    assert isinstance(result, result_type)
    assert req.opener.open.call_count == 1
    sleep.assert_not_called()


def test_read_querygen_continues(site, sleep):
    req = api.APIRequest(site, {"action": "query"})
    req.opener.open = Mock(side_effect=[
        response(b'{"query":{},"continue":{"example":"next"}}'),
        response(b'{}'),
    ])
    assert list(req.queryGen()) == [{"query": {}, "continue": {"example": "next"}}, {}]
    assert req.data["example"] == "next"
    assert req.opener.open.call_count == 2
    sleep.assert_not_called()


@pytest.mark.parametrize("write", [False, True])
def test_maxlag_retried(site, sleep, write):
    req = api.APIRequest(site, {"action": "edit" if write else "query"}, write=write)
    req.opener.open = Mock(side_effect=[
        response(b'{"error":{"code":"maxlag","info":"Waiting for replica: 6.25 seconds lagged"}}'),
        response(b'{"result":"Success"}'),
    ])
    assert req.query(False) == {"result": "Success"}
    assert req.opener.open.call_count == 2
    sleep.assert_called_once_with(6.75)


def test_api_error_not_retried(site, sleep):
    req = api.APIRequest(site, {"action": "edit"}, write=True)
    req.opener.open = Mock(side_effect=[response(b'{"error":{"code":"badtoken","info":"Invalid token"}}')])
    with pytest.raises(api.APIError) as exc:
        req.query(False)
    assert exc.value.args == ("badtoken", "Invalid token")
    assert req.opener.open.call_count == 1
    sleep.assert_not_called()


def test_invalid_json_read_retried(site, sleep):
    req = api.APIRequest(site, {"action": "query"})
    req.opener.open = Mock(side_effect=[response(b"invalid"), response(b'{"query":{}}')])
    assert req.query(False) == {"query": {}}
    assert req.opener.open.call_count == 2
    sleep.assert_called_once_with(5.5)


def test_invalid_json_read_retries_bounded(site, sleep):
    site.maxwaittime = 10
    req = api.APIRequest(site, {"action": "query"})
    req.opener.open = Mock(side_effect=[response(b"invalid"), response(b"invalid"), response(b"{}")])
    with pytest.raises(api.APIError, match="Invalid JSON response"):
        req.query(False)
    assert req.opener.open.call_count == 2
    sleep.assert_called_once_with(5.5)


def test_disabled_api_not_retried(site, sleep):
    req = api.APIRequest(site, {"action": "query"})
    req.opener.open = Mock(side_effect=[response(
        b"MediaWiki API is not enabled for this site. Add the following line to your LocalSettings.php<pre><b>$wgEnableAPI=true;</b></pre>"
    )])
    with pytest.raises(api.APIDisabled):
        req.query(False)
    assert req.opener.open.call_count == 1
    sleep.assert_not_called()


def test_write_querygen_rejected(site):
    req = api.APIRequest(site, {"action": "edit"}, write=True)
    req.opener.open = Mock()
    with pytest.raises(api.APIError, match="queryGen"):
        list(req.queryGen())
    req.opener.open.assert_not_called()


def test_write_legacy_continuation_not_followed(site, monkeypatch):
    req = api.APIRequest(site, {"action": "edit"}, write=True)
    req.opener.open = Mock(side_effect=[response(b'{"edit":{"result":"Success"},"query-continue":{"example":{"continue":"next"}}}')])
    opener = Mock(side_effect=AssertionError("Unexpected continuation request"))
    monkeypatch.setattr(api.urllib.request, "build_opener", opener)
    assert req.query()["edit"]["result"] == "Success"
    assert req.opener.open.call_count == 1
    opener.assert_not_called()
