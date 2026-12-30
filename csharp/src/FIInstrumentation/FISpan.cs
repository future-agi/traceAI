using System.ComponentModel;
using System.Diagnostics;
using System.Text.Json;
using FIInstrumentation.Types;

namespace FIInstrumentation;

/// <summary>
/// Wraps a System.Diagnostics.Activity (OTel span) with convenience methods and masking.
/// </summary>
public class FISpan : IDisposable
{
    private static readonly JsonSerializerOptions JsonOptions = new()
    {
        WriteIndented = false,
        PropertyNamingPolicy = JsonNamingPolicy.CamelCase,
    };

    private const int MaxAttributeLength = 32_000;

    private readonly Activity _activity;
    private readonly TraceConfig _config;
    private readonly bool _recording;
    private bool _disposed;

    internal FISpan(Activity activity, TraceConfig config, bool recording = true)
    {
        _activity = activity ?? throw new ArgumentNullException(nameof(activity));
        _config = config;
        _recording = recording;
    }

    /// <summary>
    /// The underlying Activity (OTel span). For a suppressed span, this is an unstarted
    /// placeholder that does not become Activity.Current and must not be started.
    /// </summary>
    public Activity Activity => _activity;

    /// <summary>
    /// The span's trace ID.
    /// </summary>
    public string TraceId => _activity.TraceId.ToString();

    /// <summary>
    /// The span's ID.
    /// </summary>
    public string SpanId => _activity.SpanId.ToString();

    // ── Convenience setters ─────────────────────────────────────

    public void SetInput(object value, FIMimeType mimeType = FIMimeType.Text)
    {
        if (!_recording) return;

        var masked = _config.Mask(SemanticConventions.InputValue, () => SerializeValue(value));
        if (masked != null)
        {
            SetAttribute(SemanticConventions.InputValue, Truncate(masked));
            SetAttribute(SemanticConventions.InputMimeType, mimeType.ToValue());
        }
    }

    public void SetOutput(object value, FIMimeType mimeType = FIMimeType.Text)
    {
        if (!_recording) return;

        var masked = _config.Mask(SemanticConventions.OutputValue, () => SerializeValue(value));
        if (masked != null)
        {
            SetAttribute(SemanticConventions.OutputValue, Truncate(masked));
            SetAttribute(SemanticConventions.OutputMimeType, mimeType.ToValue());
        }
    }

    public void SetInputMessages(List<Dictionary<string, string>> messages)
    {
        if (!_recording) return;

        var masked = _config.Mask(SemanticConventions.GenAiInputMessages, () => SafeJsonSerialize(messages));
        if (masked != null)
            SetAttribute(SemanticConventions.GenAiInputMessages, Truncate(masked));
    }

    public void SetOutputMessages(List<Dictionary<string, string>> messages)
    {
        if (!_recording) return;

        var masked = _config.Mask(SemanticConventions.GenAiOutputMessages, () => SafeJsonSerialize(messages));
        if (masked != null)
            SetAttribute(SemanticConventions.GenAiOutputMessages, Truncate(masked));
    }

    public void SetTokenCounts(long inputTokens, long outputTokens, long totalTokens)
    {
        SetAttribute(SemanticConventions.GenAiUsageInputTokens, inputTokens);
        SetAttribute(SemanticConventions.GenAiUsageOutputTokens, outputTokens);
        SetAttribute(SemanticConventions.GenAiUsageTotalTokens, totalTokens);
    }

    // Keeps the 1.0 signature so assemblies built against it still bind.
    [EditorBrowsable(EditorBrowsableState.Never)]
    public void SetTool(string name, string? description, object? parameters)
        => SetTool(name, description, parameters, toolCallId: null);

    public void SetTool(string name, string? description = null, object? parameters = null, string? toolCallId = null)
    {
        if (!_recording) return;

        SetAttribute(SemanticConventions.GenAiToolName, name);
        if (description != null)
            SetAttribute(SemanticConventions.GenAiToolDescription, description);
        if (parameters != null)
            SetAttribute(SemanticConventions.GenAiToolParameters, SafeJsonSerialize(parameters));
        if (!string.IsNullOrEmpty(toolCallId))
            SetAttribute(SemanticConventions.GenAiToolCallId, toolCallId);
    }

    /// <summary>
    /// Records the model-issued id of the tool call this span executes (gen_ai.tool.call.id).
    /// </summary>
    public void SetToolCallId(string toolCallId)
    {
        if (!_recording || string.IsNullOrEmpty(toolCallId)) return;

        SetAttribute(SemanticConventions.GenAiToolCallId, toolCallId);
    }

    public void SetError(Exception ex)
    {
        if (!_recording) return;

        var type = ex.GetType().FullName ?? ex.GetType().Name;
        var hideDetails = _config.HideErrorDetails;
        var message = hideDetails ? null : CredentialText.Replace(ex.Message);
        _activity.SetStatus(ActivityStatusCode.Error, message);
        SetAttribute(SemanticConventions.ErrorType, type);
        var tags = new ActivityTagsCollection { { "exception.type", type } };
        if (!hideDetails)
        {
            SetAttribute(SemanticConventions.ErrorMessage, message!);
            tags.Add("exception.message", message);
            tags.Add("exception.stacktrace", CredentialText.Replace(ex.StackTrace));
        }
        _activity.AddEvent(new ActivityEvent("exception", tags: tags));
    }

    // ── Generic attribute setters ───────────────────────────────

    public void SetAttribute(string key, string value)
    {
        SetAttributeValue(key, value);
    }

    public void SetAttribute(string key, long value)
    {
        SetAttributeValue(key, value);
    }

    public void SetAttribute(string key, double value)
    {
        SetAttributeValue(key, value);
    }

    public void SetAttribute(string key, bool value)
    {
        SetAttributeValue(key, value);
    }

    public void SetAttribute(string key, string[] values)
    {
        SetAttributeValue(key, values);
    }

    private void SetAttributeValue(string key, object? value)
    {
        if (_recording) _activity.SetTag(key, _config.MaskAttribute(key, value));
    }

    // ── IDisposable ─────────────────────────────────────────────

    public void Dispose()
    {
        if (_disposed) return;
        _disposed = true;
        if (!_recording)
        {
            // Dropped propagation-only activities still own an ambient scope. Suppressed
            // placeholders have no Id and were never started, so leave those untouched.
            if (_activity.Id != null) _activity.Dispose();
            return;
        }

        // Auto-set OK status if unset
        if (_activity.Status == ActivityStatusCode.Unset)
            _activity.SetStatus(ActivityStatusCode.Ok);

        _activity.Stop();
        _activity.Dispose();
        GC.SuppressFinalize(this);
    }

    // ── Helpers ─────────────────────────────────────────────────

    private static string SerializeValue(object value)
    {
        if (value is string s)
            return s;

        return SafeJsonSerialize(value);
    }

    internal static string SafeJsonSerialize(object value)
    {
        try
        {
            return JsonSerializer.Serialize(value, JsonOptions);
        }
        catch
        {
            try
            {
                return value.ToString() ?? string.Empty;
            }
            catch
            {
                // Tracing must not fail the application if both serialization paths fail.
                return string.Empty;
            }
        }
    }

    private static string Truncate(string value)
    {
        if (value.Length <= MaxAttributeLength)
            return value;
        return value[..MaxAttributeLength];
    }
}
