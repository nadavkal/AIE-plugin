"""Offline stand-ins for Jira, Slack and GitHub so the Ask-a-Human loop runs without webhooks."""
import itertools

_ids = itertools.count(1)


class MockChannel:
    def __init__(self, name):
        self.name = name
        self.posts = []  # (ticket_key, thread_id, text)
        self.replies = {}  # thread_id -> [text]

    def post(self, key, text, thread=None):
        thread = thread or f"{self.name}-{next(_ids)}"
        self.posts.append((key, thread, text))
        return thread

    def reply(self, thread, text):
        self.replies.setdefault(thread, []).append(text)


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
