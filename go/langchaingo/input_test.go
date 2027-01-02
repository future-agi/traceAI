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

func toolRounds(n int, aiText string) []llms.MessageContent {
	var messages []llms.MessageContent
	for i := range n {
		call := []llms.ContentPart{llms.ToolCall{ID: fmt.Sprint(i), Type: "function", FunctionCall: &llms.FunctionCall{Name: "search", Arguments: "{}"}}}
		if aiText != "" {
			call = append(call, llms.TextContent{Text: aiText})
		}
		messages = append(messages, llms.MessageContent{Role: llms.ChatMessageTypeAI, Parts: call},
			llms.MessageContent{Role: llms.ChatMessageTypeTool, Parts: []llms.ContentPart{llms.ToolCallResponse{ToolCallID: fmt.Sprint(i), Name: "search", Content: "result"}}})
	}
	return messages
}

func TestToolRoundsDoNotPushOutTheQuestion(t *testing.T) {
	question := []llms.MessageContent{llms.TextParts(llms.ChatMessageTypeSystem, "be short"), llms.TextParts(llms.ChatMessageTypeHuman, "the question")}
	get := llmAttributes(t, append(question, toolRounds(20, "")...))
	if got := get("input.value"); got != "the question" {
		t.Errorf("input.value = %q after tool rounds without text", got)
	}
	if role, content := get("gen_ai.input.messages.1.message.role"), get("gen_ai.input.messages.1.message.content"); role != "user" || content != "the question" {
		t.Errorf("message 1 = %q %q after tool rounds without text", role, content)
	}
	get = llmAttributes(t, append(question, toolRounds(40, "searching")...))
	if got := get("input.value"); got != "the question" {
		t.Errorf("input.value = %q after tool rounds with text", got)
	}
	if got := get(fmt.Sprintf("gen_ai.input.messages.%d.message.content", maxInputMessages)); got != "" {
		t.Errorf("message %d = %q, want no more than %d messages", maxInputMessages, got, maxInputMessages)
	}
}

func TestHideInputMessagesSwitch(t *testing.T) {
	messages := []llms.MessageContent{llms.TextParts(llms.ChatMessageTypeSystem, "private rules"), llms.TextParts(llms.ChatMessageTypeHuman, "question")}
	t.Setenv("FI_HIDE_INPUT_MESSAGES", "true")
	get := llmAttributes(t, messages)
	for _, key := range []string{"gen_ai.input.messages.0.message.role", "gen_ai.input.messages.0.message.content", "gen_ai.input.messages.1.message.content"} {
		if got := get(key); got != "" {
			t.Errorf("%s = %q with FI_HIDE_INPUT_MESSAGES", key, got)
		}
	}
	if got := get("input.value"); got != "question" {
		t.Errorf("input.value = %q, want it kept", got)
	}
}

func TestMessageWithoutRole(t *testing.T) {
	h, exp := setup(t)
	ctx := ContextWithRun(context.Background())
	h.HandleLLMGenerateContentStart(ctx, []llms.MessageContent{{Parts: []llms.ContentPart{llms.TextContent{Text: "hello"}}}})
	h.HandleLLMGenerateContentEnd(ctx, &llms.ContentResponse{Choices: []*llms.ContentChoice{{Content: "ok"}}})
	for _, a := range exp.GetSpans()[0].Attributes {
		if a.Key == "gen_ai.input.messages.0.message.role" {
			t.Errorf("role %q recorded for a message without a role", a.Value.AsString())
		}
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
