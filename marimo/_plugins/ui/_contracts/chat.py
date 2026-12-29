# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

from dataclasses import dataclass
from types import NoneType
from typing import TYPE_CHECKING, Annotated, Literal, NotRequired

from marimo._ai._types import ChatMessage, ChatModelConfig
from marimo._plugins.ui._contracts.model import (
    RPC,
    Default,
    Description,
    ModelContract,
)
from marimo._utils.typing import TypedDict

if TYPE_CHECKING:
    from pydantic import GetCoreSchemaHandler
    from pydantic_core import CoreSchema


class _Json:
    @classmethod
    def __get_pydantic_core_schema__(
        cls, source: object, handler: GetCoreSchemaHandler
    ) -> CoreSchema:
        return {"type": "any", "ref": "ChatJsonValue"}


Json = Annotated[object, _Json]


class ChatSettings(TypedDict):
    """Generation settings passed to the callable. Null leaves a setting unspecified."""

    max_tokens: Annotated[
        int | None, Description("Maximum number of tokens in the reply.")
    ]
    temperature: Annotated[
        float | None,
        Description(
            "Sampling temperature. Higher values increase randomness."
        ),
    ]
    top_p: Annotated[
        float | None,
        Description("Cumulative probability cutoff for token sampling."),
    ]
    top_k: Annotated[
        int | None,
        Description("Number of candidate tokens to consider at each step."),
    ]
    frequency_penalty: Annotated[
        float | None,
        Description("Penalty based on how often a token appeared."),
    ]
    presence_penalty: Annotated[
        float | None, Description("Penalty for a token that already appeared.")
    ]


ChatConfig = TypedDict(
    "ChatConfig",
    {
        "label": Annotated[
            str | None, Description("Markdown label, or null for no label.")
        ],
        "prompts": NotRequired[
            Annotated[
                list[str], Description("Suggested prompts. Omit for none.")
            ]
        ],
        "show-configuration-controls": Annotated[
            bool,
            Description(
                "Let the user adjust generation settings in this view."
            ),
        ],
        "config": Annotated[
            ChatSettings, Description("Initial settings for new prompts.")
        ],
        "allow-attachments": Annotated[
            bool | list[str],
            Description(
                "Allow all files, no files, or a list of accepted file types."
            ),
        ],
        "max-height": NotRequired[
            Annotated[
                int,
                Description("Maximum height in pixels. Omit for no limit."),
            ]
        ],
        "disabled": NotRequired[
            Annotated[
                bool,
                Default(False),
                Description("Disable new prompts. Defaults to false."),
            ]
        ],
    },
)
ChatConfig.__doc__ = "Input options and initial settings for a chat view."


class ChatWireMessage(TypedDict):
    """One AI SDK UI message. Parts preserve structured content across reconnects."""

    id: Annotated[str, Description("Stable ID of this transcript entry.")]
    role: Annotated[
        Literal["user", "assistant", "system"],
        Description("Author of the message."),
    ]
    content: Annotated[
        str | None,
        Description(
            "Text or rendered content for Python. Null for parts without text."
        ),
    ]
    parts: Annotated[
        list[dict[str, Json]],
        Description(
            "AI SDK UI message parts in display order, including files and tool results."
        ),
    ]
    metadata: NotRequired[
        Annotated[
            Json,
            Description("Optional application metadata for this message."),
        ]
    ]


class ChatValue(TypedDict):
    """The saved conversation."""

    reply_to: NotRequired[
        Annotated[
            str,
            Description(
                "For a client-completed structured turn, the request_id of its finish event. Omit on history edits."
            ),
        ]
    ]

    messages: Annotated[
        list[ChatWireMessage],
        Description(
            "Messages in chronological order. An empty list clears the conversation."
        ),
    ]


@dataclass(frozen=True)
class _WireType:
    """Describe the JSON input before the runtime builds Python chat objects."""

    schema: type

    def __get_pydantic_core_schema__(
        self, source: object, handler: GetCoreSchemaHandler
    ) -> CoreSchema:
        return handler.generate_schema(self.schema)


@dataclass
class SendMessageRequest:
    """Start one turn with the complete conversation, including the new prompt."""

    messages: Annotated[
        list[Annotated[ChatMessage, _WireType(ChatWireMessage)]],
        Description(
            "Messages in chronological order, including the new input."
        ),
    ]
    config: Annotated[
        ChatModelConfig,
        _WireType(ChatSettings),
        Description("Settings for this turn."),
    ]
    request_id: Annotated[
        str | None,
        Description(
            "Unique ID for matching live events and cancelling this turn. Omit to generate one in Python."
        ),
    ] = None


@dataclass
class CancelPromptRequest:
    """Stop one pending turn without affecting other turns."""

    request_id: Annotated[
        str, Description("The request_id sent with the prompt.")
    ]


class ChatState(TypedDict):
    """Shared state excludes in-progress replies."""

    value: Annotated[
        ChatValue,
        Description(
            "Replace the transcript after a structured reply or a history edit."
        ),
    ]


class _Turn(TypedDict):
    message_id: Annotated[
        str,
        Description(
            "The request_id of the prompt. Use this ID to group events within a model."
        ),
    ]


class ChatStart(_Turn):
    """Open a local draft for this turn. Ignore events for turns whose start was missed."""

    type: Annotated[Literal["start"], Description("Start of a turn.")]
    message: Annotated[
        ChatWireMessage,
        Description(
            "Last input message. Replace an existing entry with the same ID for tool continuations."
        ),
    ]


class ChatChunk(_Turn):
    """Feed this chunk to the AI SDK UI message stream in arrival order."""

    type: Annotated[Literal["chunk"], Description("Incremental reply data.")]
    content: Annotated[
        dict[str, Json],
        Description(
            "One AI SDK UIMessageChunk, including block IDs and deltas."
        ),
    ]


class ChatFinish(_Turn):
    """Close the draft stream. Only the sender may submit a structured reply."""

    type: Annotated[Literal["finish"], Description("End of a turn.")]
    status: Annotated[
        Literal["python", "client", "cancelled"],
        Description(
            "Python saves plain replies. The initiating client saves structured replies. "
            "Cancellation alone saves nothing. On Stop, the editor's initiating view saves the partial reply."
        ),
    ]


class ChatError(_Turn):
    """Stop the stream and discard the failed draft."""

    type: Annotated[Literal["error"], Description("Generation failed.")]
    error: Annotated[
        str, Description("Failure reported by the Python callable.")
    ]


ChatEvent = ChatStart | ChatChunk | ChatFinish | ChatError

CHAT_CONTRACT = ModelContract(
    id="marimo.ui.chat.v1",
    summary="Exchange messages with a Python callable.",
    description=(
        "Group live events by message_id from start through finish or error. "
        "Display the draft until Python confirms the transcript. "
        "On reconnect, read value.messages without replaying chunks."
    ),
    config=ChatConfig,
    state=ChatState,
    messages=ChatEvent,
    rpcs={
        "send_prompt": RPC(
            args=SendMessageRequest,
            result=NoneType,
            summary="Start a reply and return once generation is scheduled.",
            description="One turn at a time until saved. Match message_id to request_id until finish or error. Save client responses with reply_to within 30 seconds.",
        ),
        "cancel_prompt": RPC(
            args=CancelPromptRequest,
            result=NoneType,
            summary="Cancel a pending reply by request ID.",
            description="A missing or completed turn has no effect.",
        ),
    },
)
