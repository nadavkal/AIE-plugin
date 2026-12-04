"""Offline stand-ins for Jira, Slack and GitHub so the Ask-a-Human loop runs without webhooks."""
import itertools

_ids = itertools.count(1)


class MockChannel:
    def __init__(self, name):
        self.name = name
        self.posts = []  # (ticket_key, thread_id, text)
        self.replies = {}  # thread_id -> [text]
        self.incoming = {}  # thread_id -> [text] not yet fetched

    def post(self, key, text, thread=None):
        """Returns the new message's id; with no thread it also names the new thread."""
        msg = f"{self.name}:{key}:{next(_ids)}"
        self.posts.append((key, thread or msg, text))
        return msg

    def reply(self, thread, text):
        self.replies.setdefault(thread, []).append(text)

    def human_says(self, thread, text):
        """Test helper: a person answers in a thread (what fetch_replies will see)."""
        self.incoming.setdefault(thread, []).append(text)

    def fetch_replies(self, threads, own=()):
        out = {th: self.incoming.pop(th) for th in threads if self.incoming.get(th)}
        return out


class MockJira(MockChannel):
    def __init__(self, issues=None):
        super().__init__("jira")
        self.issues = issues or {}  # key -> {"summary", "description", "type", "priority", "reporter"}
        self.status = {}
        self.labels = {}

    def get_issue(self, key):
        return self.issues[key]

    def set_status(self, key, status):
        self.status[key] = status

    def remove_label(self, key, label):
        self.labels.setdefault(key, set()).discard(label)


class MockLogs:
    def __init__(self, lines=None):
        self.lines = lines or {}  # key -> [log line]

    def search(self, key):
        return self.lines.get(key, [])


def mock_adapters(issues=None, logs=None):
    return {"jira": MockJira(issues), "slack": MockChannel("slack"), "github": MockChannel("github"),
            "logs": MockLogs(logs)}
