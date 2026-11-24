import json, os, sys
import boto3, pytest
from moto import mock_aws

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))
os.environ.update(AWS_DEFAULT_REGION="us-east-1", AWS_ACCESS_KEY_ID="x", AWS_SECRET_ACCESS_KEY="x",
                  ATTENDANCE_TABLE="att", NOTICES_TABLE="not")
import app  # noqa: E402


def ev(route, body=None, path=None):
    return {"routeKey": route, "body": json.dumps(body) if body is not None else None,
            "pathParameters": path,
            "requestContext": {"authorizer": {"jwt": {"claims": {"email": "teacher@x.com"}}}}}


def call(*a, **k):
    r = app.lambda_handler(ev(*a, **k), None)
    return r["statusCode"], json.loads(r["body"])


@pytest.fixture(autouse=True)
def aws():
    with mock_aws():
        app._ddb = app._sns = None
        os.environ.pop("TOPIC_ARN", None)
        d = boto3.resource("dynamodb")
        d.create_table(TableName="att", BillingMode="PAY_PER_REQUEST",
            AttributeDefinitions=[{"AttributeName": "roll", "AttributeType": "S"}, {"AttributeName": "date", "AttributeType": "S"}],
            KeySchema=[{"AttributeName": "roll", "KeyType": "HASH"}, {"AttributeName": "date", "KeyType": "RANGE"}])
        d.create_table(TableName="not", BillingMode="PAY_PER_REQUEST",
            AttributeDefinitions=[{"AttributeName": "pk", "AttributeType": "S"}, {"AttributeName": "sk", "AttributeType": "S"}],
            KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"}, {"AttributeName": "sk", "KeyType": "RANGE"}])
        yield


def mark(date, **statuses):
    return call("POST /attendance", {"date": date, "records": [{"roll": k, "status": v} for k, v in statuses.items()]})


def test_mark_and_view_attendance():
    assert mark("2026-11-03", r1="Present", r2="Absent")[0] == 200
    mark("2026-11-04", r1="Present"); mark("2026-11-05", r1="Absent")
    code, d = call("GET /attendance/{roll}", path={"roll": "r1"})  # lowercase input is normalised
    assert code == 200 and d["summary"] == {"total": 3, "present": 2, "absent": 1, "percentage": 66.7}
    assert d["records"][0]["date"] == "2026-11-05"  # newest first


def test_remarking_same_day_overwrites():
    mark("2026-11-03", r1="Absent"); mark("2026-11-03", r1="Present")
    _, d = call("GET /attendance/{roll}", path={"roll": "R1"})
    assert d["summary"]["total"] == 1 and d["summary"]["present"] == 1


def test_unknown_roll_returns_empty_summary():
    code, d = call("GET /attendance/{roll}", path={"roll": "NOPE1"})
    assert code == 200 and d["summary"]["total"] == 0 and d["summary"]["percentage"] is None


def test_attendance_validation():
    assert mark("2026-13-40", r1="Present")[0] == 400
    assert mark("2026-11-03", r1="Maybe")[0] == 400
    assert mark("2026-11-03", **{"bad roll!": "Present"})[0] == 400
    assert call("POST /attendance", {"date": "2026-11-03", "records": []})[0] == 400
    assert call("GET /attendance/{roll}", path={"roll": "x" * 30})[0] == 400


def test_notices_newest_first():
    assert call("POST /notices", {"title": "First", "message": "hello"})[0] == 201
    call("POST /notices", {"title": "Second", "message": "world"})
    code, d = call("GET /notices")
    assert code == 200 and [n["title"] for n in d["notices"]] == ["Second", "First"]


def test_notice_validation():
    assert call("POST /notices", {"title": "", "message": "x"})[0] == 400
    assert call("POST /notices", {"title": "t", "message": "x" * 1001})[0] == 400


def test_notice_sends_sns_email():
    topic = boto3.client("sns").create_topic(Name="t")["TopicArn"]
    os.environ["TOPIC_ARN"] = topic
    code, d = call("POST /notices", {"title": "Exam", "message": "Monday 9am"})
    assert code == 201 and d["emailed"] is True


def test_notice_saved_even_if_sns_fails():
    os.environ["TOPIC_ARN"] = "arn:aws:sns:us-east-1:123456789012:missing"
    code, d = call("POST /notices", {"title": "Exam", "message": "Monday"})
    assert code == 201 and d["emailed"] is False
    assert len(call("GET /notices")[1]["notices"]) == 1


def test_unknown_route():
    assert call("GET /nothing")[0] == 404
