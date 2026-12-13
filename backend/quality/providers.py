"""Vision-model providers; network-free fake provider support."""
class FakeVisionProvider:
    def __init__(self, reply=None):
        self.reply = reply
    def check(self, data_url, prompt):
        if callable(self.reply):
            return self.reply(data_url, prompt)
        return self.reply
