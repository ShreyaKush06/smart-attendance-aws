"""Serverless Smart Attendance and Notice Board - AWS Lambda backend (HTTP API, payload v2).

Public routes (students):
  GET  /notices                latest notices
  GET  /attendance/{roll}      attendance records + summary for one roll number
Teacher routes (Cognito JWT required, enforced by API Gateway):
  POST /attendance             mark attendance for many students on a date
  POST /notices                post a notice (optionally emails subscribers via SNS)
"""
import json
import os
import re
import uuid
from datetime import datetime, timezone
from decimal import Decimal
from urllib.parse import unquote

import boto3
from boto3.dynamodb.conditions import Key

_ddb = None
_sns = None

ROLL_RE = re.compile(r"^[A-Za-z0-9_-]{1,20}$")
STATUSES = ("Present", "Absent")


class BadRequest(Exception):
    pass


def _db():
    global _ddb
    if _ddb is None:
        _ddb = boto3.resource("dynamodb")
    return _ddb


def attendance_table():
    return _db().Table(os.environ["ATTENDANCE_TABLE"])


def notices_table():
    return _db().Table(os.environ["NOTICES_TABLE"])


def sns():
    global _sns
    if _sns is None:
        _sns = boto3.client("sns")
    return _sns


def _default(o):
    if isinstance(o, Decimal):
        return int(o) if o == o.to_integral_value() else float(o)
    raise TypeError


def resp(status, body):
    return {"statusCode": status, "headers": {"Content-Type": "application/json"},
            "body": json.dumps(body, default=_default)}


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def teacher(event):
    claims = event.get("requestContext", {}).get("authorizer", {}).get("jwt", {}).get("claims", {})
    return claims.get("email") or claims.get("sub") or "unknown"


def load_json(event):
    try:
        data = json.loads(event.get("body") or "{}")
    except json.JSONDecodeError:
        raise BadRequest("invalid JSON")
    if not isinstance(data, dict):
        raise BadRequest("body must be a JSON object")
    return data


def valid_date(s):
    try:
        datetime.strptime(s, "%Y-%m-%d")
        return s
    except (TypeError, ValueError):
        raise BadRequest("date must be YYYY-MM-DD")


# ---------------- attendance ----------------
def mark_attendance(event):
    data = load_json(event)
    date = valid_date(data.get("date") or datetime.now(timezone.utc).strftime("%Y-%m-%d"))
    records = data.get("records")
    if not isinstance(records, list) or not 1 <= len(records) <= 200:
        raise BadRequest("records must be a list of 1-200 entries")
    clean = {}
    for r in records:
        roll = str((r or {}).get("roll", "")).strip().upper()
        status = (r or {}).get("status")
        if not ROLL_RE.match(roll):
            raise BadRequest(f"invalid roll number: {roll[:25]!r}")
        if status not in STATUSES:
            raise BadRequest("status must be 'Present' or 'Absent'")
        clean[roll] = status  # last entry wins if a roll is repeated
    by, ts = teacher(event), now_iso()
    with attendance_table().batch_writer() as batch:
        for roll, status in clean.items():
            batch.put_item(Item={"roll": roll, "date": date, "status": status,
                                 "markedBy": by, "markedAt": ts})
    return resp(200, {"date": date, "saved": len(clean)})


def get_attendance(event):
    roll = unquote(event["pathParameters"]["roll"]).strip().upper()
    if not ROLL_RE.match(roll):
        raise BadRequest("invalid roll number")
    items, kwargs = [], {"KeyConditionExpression": Key("roll").eq(roll), "ScanIndexForward": False}
    while True:
        r = attendance_table().query(**kwargs)
        items.extend(r["Items"])
        if "LastEvaluatedKey" not in r:
            break
        kwargs["ExclusiveStartKey"] = r["LastEvaluatedKey"]
    present = sum(1 for i in items if i["status"] == "Present")
    total = len(items)
    pct = round(100 * present / total, 1) if total else None
    return resp(200, {"roll": roll,
                      "records": [{"date": i["date"], "status": i["status"]} for i in items],
                      "summary": {"total": total, "present": present,
                                  "absent": total - present, "percentage": pct}})


# ---------------- notices ----------------
def post_notice(event):
    data = load_json(event)
    title = str(data.get("title") or "").strip()
    message = str(data.get("message") or "").strip()
    if not title or len(title) > 100:
        raise BadRequest("title is required (max 100 chars)")
    if not message or len(message) > 1000:
        raise BadRequest("message is required (max 1000 chars)")
    ts = now_iso()
    nid = uuid.uuid4().hex[:12]
    item = {"pk": "NOTICE", "sk": f"{ts}#{nid}", "noticeId": nid, "title": title,
            "message": message, "date": ts[:10], "postedBy": teacher(event)}
    notices_table().put_item(Item=item)
    topic = os.environ.get("TOPIC_ARN")
    emailed = False
    if topic:
        try:
            sns().publish(TopicArn=topic, Subject=f"New notice: {title}"[:100], Message=message)
            emailed = True
        except Exception as e:  # notice is saved even if email fails
            print("SNS ERROR", repr(e))
    return resp(201, {"noticeId": nid, "title": title, "message": message,
                      "date": item["date"], "emailed": emailed})


def list_notices(event):
    r = notices_table().query(KeyConditionExpression=Key("pk").eq("NOTICE"),
                              ScanIndexForward=False, Limit=20)
    return resp(200, {"notices": [{"id": i["noticeId"], "title": i["title"],
                                   "message": i["message"], "date": i["date"]} for i in r["Items"]]})


ROUTES = {
    "POST /attendance": mark_attendance,
    "GET /attendance/{roll}": get_attendance,
    "POST /notices": post_notice,
    "GET /notices": list_notices,
}


def lambda_handler(event, context):
    handler = ROUTES.get(event.get("routeKey"))
    if not handler:
        return resp(404, {"error": "not found"})
    try:
        return handler(event)
    except BadRequest as e:
        return resp(400, {"error": str(e)})
    except Exception as e:  # noqa: BLE001
        print("ERROR", repr(e))
        return resp(500, {"error": "internal error"})
