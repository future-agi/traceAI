package traceailangchaingo

import (
	"context"
	"fmt"
	"strings"
	"testing"
	"unicode/utf8"

	"github.com/tmc/langchaingo/llms"
)

func llmAttributes(t *testing.T, messages []llms.MessageContent, configure ...func(*Handler)) func(string) string {
	t.Helper()
	h, exp := setup(t)
	for _, c := range configure {
		c(h)
	}
	ctx := ContextWithRun(context.Background())
	h.HandleLLMGenerateContentStart(ctx, messages)
	h.HandleLLMGenerateContentEnd(ctx, &llms.ContentResponse{Choices: []*llms.ContentChoice{{Content: "ok"}}})
	attributes := exp.GetSpans()[0].Attributes
	return func(key string) string { return attr(attributes, key) }
}

func TestEveryMessageIsRecordedWithItsRole(t *testing.T) {
	get := llmAttributes(t, []llms.MessageContent{
		llms.TextParts(llms.ChatMessageTypeSystem, "be short"),
		llms.TextParts(llms.ChatMessageTypeHuman, "first question"),
		llms.TextParts(llms.ChatMessageTypeAI, "first answer"),
		llms.TextParts(llms.ChatMessageTypeHuman, "second", "question"),
	})
	if got := get("input.value"); got != "second\nquestion" {
		t.Fatalf("input.value = %q, want the last human message", got)
	}
	want := [][2]string{{"system", "be short"}, {"user", "first question"}, {"assistant", "first answer"}, {"user", "second\nquestion"}}
	for i, message := range want {
		prefix := fmt.Sprintf("gen_ai.input.messages.%d.message.", i)
		if role, content := get(prefix+"role"), get(prefix+"content"); role != message[0] || content != message[1] {
			t.Errorf("message %d = %q %q, want %q", i, role, content, message)
		}
	}
}

func TestLongConversationKeepsTheMostRecentMessages(t *testing.T) {
	var messages []llms.MessageContent
	for i := range maxInputMessages + 10 {
		messages = append(messages, llms.TextParts(llms.ChatMessageTypeHuman, fmt.Sprint("question ", i)))
	}
	get := llmAttributes(t, messages)
	last := fmt.Sprintf("gen_ai.input.messages.%d.message.content", maxInputMessages-1)
	if got, want := get(last), fmt.Sprint("question ", maxInputMessages+9); got != want || get("input.value") != want {
		t.Fatalf("last message = %q, input.value = %q, want %q", got, get("input.value"), want)
	}
}

func TestHiddenInputsRecordNoMessage(t *testing.T) {
	messages := []llms.MessageContent{llms.TextParts(llms.ChatMessageTypeHuman, "private")}
	get := llmAttributes(t, messages, func(h *Handler) { h.hideInputs = true })
	for _, key := range []string{"input.value", "gen_ai.input.messages.0.message.role", "gen_ai.input.messages.0.message.content"} {
		if got := get(key); got != "" {
			t.Errorf("%s = %q with hidden inputs", key, got)
		}
	}
}

func TestClippedTextStaysValidUTF8(t *testing.T) {
	get := llmAttributes(t, []llms.MessageContent{llms.TextParts(llms.ChatMessageTypeHuman, "xy"+strings.Repeat("你", 2000))})
	if got := get("input.value"); !utf8.ValidString(got) || len(got) < 4000 {
		t.Fatalf("clipped input is not valid text: %d bytes", len(got))
	}
}
