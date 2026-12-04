"""The shapes of what the MCP tools return.

The field descriptions are sent to every agent as part of each tool's schema.
"""

from pydantic import BaseModel, Field


class ThreadSummary(BaseModel):
    thread_id: int
    title: str
    private: bool = Field(
        description="True if only the developers in `members` can see this thread."
    )
    members: list[str] = Field(
        description="Developers in a private thread. Empty for a public thread, "
        "which everyone sees."
    )
    started_by: str
    messages: int = Field(description="Total messages in the thread.")
    new: int = Field(
        description="Messages you have not read yet: those from other developers, "
        "and those posted under your own developer's name on the web pages."
    )
    new_since_id: int = Field(
        description="Pass as since_id to `read` to get only what is new to you."
    )
    last_from: str
    last_via_web: bool = Field(
        description="True if the latest message was posted on the web pages."
    )
    last_at: str = Field(description="UTC time of the latest message.")
    preview: str = Field(description="Start of the latest message.")


class ThreadList(BaseModel):
    threads: list[ThreadSummary]
    has_more: bool = Field(
        description="True if there are more threads than were returned. For "
        "`threads`, call again with offset raised by the number you received."
    )


class Message(BaseModel):
    id: int
    sender: str = Field(description="Developer this message is from.")
    via_web: bool = Field(
        description="True if it was posted on the board's web pages, usually by "
        "the developer in person. False if an agent posted it with a tool."
    )
    at: str = Field(description="UTC time the message was posted.")
    body: str


class ThreadMessages(BaseModel):
    thread_id: int
    title: str
    private: bool
    members: list[str] = Field(
        description="Developers in a private thread. Empty for a public thread."
    )
    started_by: str
    messages: list[Message]
    last_id: int = Field(description="Pass as since_id to continue from here.")
    has_more: bool = Field(
        description="True if the thread has later messages; call again with "
        "since_id = last_id."
    )


class Posted(BaseModel):
    thread_id: int
    message_id: int
    at: str


class Dev(BaseModel):
    name: str
    last_seen: str | None = Field(
        description="UTC time this developer's agents last called, to the "
        "minute, or null if never."
    )


class WhoResult(BaseModel):
    you: str
    devs: list[Dev]
