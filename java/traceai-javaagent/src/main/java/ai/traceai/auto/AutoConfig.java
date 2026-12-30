package ai.traceai.auto;

import ai.traceai.TraceConfig;
import io.opentelemetry.sdk.trace.samplers.Sampler;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.*;

/** Immutable resolved configuration. No startup network requests or credential logging. */
public final class AutoConfig {
    final Map<String, String> values;
    final TraceConfig masking;
    /** The hide switches this agent reads. */
    private static final List<String> HIDE_SWITCHES = List.of("FI_HIDE_INPUTS", "FI_HIDE_OUTPUTS", "FI_HIDE_INPUT_MESSAGES", "FI_HIDE_OUTPUT_MESSAGES",
        "FI_HIDE_INPUT_TEXT", "FI_HIDE_OUTPUT_TEXT", "FI_HIDE_INPUT_IMAGES", "FI_HIDE_LLM_INVOCATION_PARAMETERS", "FI_HIDE_ERROR_DETAILS");
    /** Hide switches already reported in this JVM: one warning per variable, however often the configuration is resolved. */
    private static final Set<String> HIDE_WARNED = java.util.concurrent.ConcurrentHashMap.newKeySet();
    /** Config file warnings already printed in this JVM: one per file and cause, however often the configuration is resolved. */
    private static final Set<String> FILE_WARNED = java.util.concurrent.ConcurrentHashMap.newKeySet();
    /** The hide switches that are on. */
    private final Set<String> hidden;
    final double sampleRate;
    private final boolean sampleRateConfigured;
    final int maxBodyBytes;
    // Even ignored/incomplete FI credentials remain private; never expose this list in diagnostics.
    final List<String> credentialValues;

    public static AutoConfig resolve(Map<String, ?> overrides) {
        return resolve(overrides, System.getenv());
    }
    static AutoConfig resolve(Map<String, ?> overrides, Map<String, String> environment) {
        return resolve(overrides, environment, Path.of(System.getProperty("user.dir", ".")));
    }
    static AutoConfig resolve(Map<String, ?> overrides, Map<String, String> environment, Path workingDirectory) {
        Map<String, String> result = new LinkedHashMap<>();
        String path = String.valueOf(overrides.containsKey("config_file") ? overrides.get("config_file") : overrides.containsKey("FI_CONFIG_FILE") ? overrides.get("FI_CONFIG_FILE") : environment.getOrDefault("FI_CONFIG_FILE", "futureagi.toml"));
        // A config file that is there but cannot be used is reported, never dropped without a word; none of its settings apply.
        List<String> lines = List.of();
        String unusable = null;
        try { lines = Files.readAllLines(Path.of(path)); }
        catch (java.nio.charset.CharacterCodingException error) { unusable = "it is not valid UTF-8 and could not be decoded"; }
        catch (Exception error) { unusable = "it could not be read"; }
        try {
            boolean first = true;
            for (String line : lines) {
                // Editors on Windows write a UTF-8 byte order mark first. It is not part of the first key.
                if (first && line.startsWith("﻿")) line = line.substring(1);
                first = false;
                line = stripComment(line).trim();
                if (line.isEmpty() || line.startsWith("[")) continue;
                String[] pair = line.split("=", 2); if (pair.length != 2) continue;
                String key = envKey(pair[0].trim()), value = pair[1].trim();
                // A hide switch someone set must never be dropped: a value that cannot be decoded is kept as written, so it hides.
                boolean hide = key.startsWith("FI_HIDE_");
                if (value.startsWith("[")) {
                    Object array = WireCore.parse(value);
                    if (array instanceof List) value = String.join(",", WireCore.list(array).stream().map(String::valueOf).toList());
                    else if (!hide) continue;
                } else if (value.startsWith("\"")) {
                    Object parsed = WireCore.parse(value);
                    if (parsed instanceof String) value = (String)parsed;
                    else if (!hide) continue;
                } else if (hide && value.length() >= 2 && value.startsWith("'") && value.endsWith("'")) {
                    // A single-quoted string is its text, as in readProfile. Other settings keep their value as written.
                    value = value.substring(1, value.length() - 1);
                }
                result.put(key, value);
            }
        } catch (Exception ignored) { }
        Map<String, String> file = new LinkedHashMap<>(result), explicit = new LinkedHashMap<>();
        // A blank hide switch is not set, so it does not replace the value of a lower source.
        environment.forEach((k, v) -> { if (blankHide(k, v)) return; if (k.startsWith("FI_") || k.equals("OTEL_SDK_DISABLED") || k.equals("OTEL_SERVICE_NAME") || k.equals("OTEL_RESOURCE_ATTRIBUTES") || k.equals("OTEL_SPAN_ATTRIBUTE_COUNT_LIMIT") || k.equals("OTEL_ATTRIBUTE_COUNT_LIMIT") || k.equals("OTEL_TRACES_SAMPLER") || k.equals("OTEL_TRACES_SAMPLER_ARG")) result.put(k, v); });
        overrides.forEach((k, v) -> {
            if (v == null) return;
            String key = envKey(k);
            boolean names = key.equals("FI_INSTRUMENTATIONS") || key.equals("FI_DISABLED_INSTRUMENTATIONS");
            String text = names && v instanceof Collection ? String.join(",", ((Collection<?>)v).stream().map(String::valueOf).toList()) : v instanceof Map || v instanceof Collection ? WireCore.dump(v) : String.valueOf(v);
            if (!blankHide(key, text)) explicit.put(key, text);
        });
        result.putAll(explicit);
        String profile = result.getOrDefault("FI_PROFILE", "default");
        List<Map<String, String>> profiles = fiProfiles(environment, profile, workingDirectory);
        Map<String, String> resolved = new LinkedHashMap<>();
        for (var source : profiles) resolved.putAll(source);
        resolved.putAll(result); result.clear(); result.putAll(resolved);
        result.remove("FI_API_KEY"); result.remove("FI_SECRET_KEY");
        List<String> credentialValues = new ArrayList<>();
        // Low-to-high source order: a partial source cannot overwrite either half of a complete pair.
        for (int i = 0; i < profiles.size(); i++) resolvePair(result, profiles.get(i), i == 0 ? "fi user profile" : "fi project profile", credentialValues);
        resolvePair(result, file, "config file", credentialValues);
        resolvePair(result, environment, "environment", credentialValues);
        resolvePair(result, explicit, "explicit arguments", credentialValues);
        // The agent only sends traces, so the collector's own address takes the place of the base URL; a base URL in code comes first.
        String traces = ai.traceai.TracesUrl.base(environment.get(ai.traceai.TracesUrl.VARIABLE));
        result.remove(ai.traceai.TracesUrl.VARIABLE);
        if (explicit.containsKey("FI_BASE_URL")) traces = null;
        if (traces != null) result.put("FI_BASE_URL", traces);
        result.putIfAbsent("FI_BASE_URL", "https://api.futureagi.com");
        String directory = "DEFAULT_PROJECT_NAME";
        try { Path name = Path.of(System.getProperty("user.dir", "")).toAbsolutePath().getFileName(); if (name != null && !name.toString().isBlank()) directory = name.toString(); } catch (RuntimeException ignored) { }
        String service = result.get("OTEL_SERVICE_NAME");
        if (!WireCore.truth(result.get("FI_PROJECT_NAME"))) result.put("FI_PROJECT_NAME", service != null && !service.isBlank() ? service : directory);
        result.putIfAbsent("FI_PROJECT_VERSION_NAME", "DEFAULT_PROJECT_VERSION_NAME");
        result.putIfAbsent("FI_EVAL_TAGS", "[]"); result.putIfAbsent("FI_METADATA", "{}");
        result.putIfAbsent("FI_PROJECT_TYPE", "observe"); result.putIfAbsent("FI_WIRE_CAPTURE", "true");
        result.putIfAbsent("FI_WIRE_MAX_BODY_BYTES", "4194304"); result.putIfAbsent("FI_AUTO_DEBUG", "false");
        result.putIfAbsent("FI_GOOGLE_ADK_SKIP_WRAPPED_CALLS", "false");
        result.put("FI_CONFIG_FILE", path);
        AutoConfig built = new AutoConfig(result, credentialValues);
        built.tracesUrl = traces;
        String insecure = result.get(ai.traceai.KeyTransport.ALLOW_INSECURE_SETTING);
        built.insecureHttp = insecure == null ? "" : insecure.equals("true") ? "1" : insecure;
        Map<String, String> headerVariables = new LinkedHashMap<>();
        for (String name : List.of("OTEL_EXPORTER_OTLP_HEADERS", "OTEL_EXPORTER_OTLP_TRACES_HEADERS")) if (environment.get(name) != null) headerVariables.put(name, environment.get(name));
        built.ambient = Map.copyOf(headerVariables);
        if (unusable != null) built.reportUnusableFile(path, unusable);
        return built;
    }
    /**
     * Reports a config file that is there but cannot be used: once per file and cause in this JVM, by its path and never
     * by its content. The path is printed through the same masking as the doctor report's FI_CONFIG_FILE, so a credential
     * inside it is not printed. A path with no regular file behind it (a file that is not there, a directory) is not reported.
     */
    private void reportUnusableFile(String path, String cause) {
        try { if (!Files.isRegularFile(Path.of(path))) return; } catch (RuntimeException error) { return; }
        String shown;
        try { shown = masked().get("FI_CONFIG_FILE"); } catch (RuntimeException error) { shown = "<masked>"; }
        String message = "[traceai-auto] Config file " + shown + " is not used: " + cause + ", so none of its settings apply";
        if (FILE_WARNED.add(message)) System.err.println(message);
    }
    /** fi's named-profile files, kept as separate atomic sources even across project/user layers. */
    private static List<Map<String, String>> fiProfiles(Map<String, String> environment, String profile, Path directory) {
        Map<String, String> user = Map.of(), project = Map.of();
        try {
            String xdg = environment.get("XDG_CONFIG_HOME"), home = environment.getOrDefault("HOME", environment.get("USERPROFILE"));
            if (xdg != null && !xdg.isBlank()) user = readProfile(Path.of(xdg, "fi", "config.toml"), profile);
            else if (home != null && !home.isBlank()) user = readProfile(Path.of(home, ".config", "fi", "config.toml"), profile);
        } catch (RuntimeException ignored) { }
        try {
            for (Path parent = directory.toAbsolutePath().normalize(); parent != null; parent = parent.getParent()) {
                Path file = parent.resolve(".fi/config.toml");
                if (Files.isRegularFile(file)) { project = readProfile(file, profile); break; }
            }
        } catch (RuntimeException ignored) { }
        return List.of(user, project);
    }
    private static Map<String, String> readProfile(Path file, String profile) {
        Map<String, String> result = new LinkedHashMap<>();
        try (var in = Files.newInputStream(file)) {
            byte[] bytes = in.readNBytes(262145); if (bytes.length > 262144) return Map.of();
            boolean selected = false;
            for (String raw : new String(bytes, java.nio.charset.StandardCharsets.UTF_8).split("\\R")) {
                String line = stripComment(raw).trim();
                if (line.startsWith("[")) {
                    selected = false;
                    if (line.startsWith("[profiles.") && line.endsWith("]")) {
                        String name = line.substring(10, line.length() - 1).trim();
                        if (name.startsWith("\"")) { Object decoded = WireCore.parse(name); if (!(decoded instanceof String)) continue; name = (String)decoded; }
                        selected = name.equals(profile);
                    }
                    continue;
                }
                if (!selected || line.isEmpty()) continue;
                String[] pair = line.split("=", 2); if (pair.length != 2) continue;
                String key = pair[0].trim();
                if (!Set.of("api_key", "secret_key", "base_url", "project").contains(key)) continue;
                String value = pair[1].trim(); Object parsed = value.startsWith("\"") ? WireCore.parse(value) : value.startsWith("'") && value.endsWith("'") && value.length() >= 2 ? value.substring(1, value.length() - 1) : null;
                if (parsed instanceof String text) result.put(key.equals("project") ? "FI_PROJECT_NAME" : envKey(key), text);
            }
        } catch (Exception ignored) { return Map.of(); }
        return result;
    }
    private static void resolvePair(Map<String, String> result, Map<String, String> source, String name, List<String> credentials) {
        String key = source.get("FI_API_KEY"), secret = source.get("FI_SECRET_KEY");
        if (key != null) credentials.add(key); if (secret != null) credentials.add(secret);
        boolean hasKey = key != null && !key.isBlank(), hasSecret = secret != null && !secret.isBlank();
        if (hasKey && hasSecret) { result.put("FI_API_KEY", key); result.put("FI_SECRET_KEY", secret); }
        else if (hasKey || hasSecret) System.err.println("[traceai-auto] Ignoring incomplete credentials from " + name + "; missing " + (hasKey ? "FI_SECRET_KEY" : "FI_API_KEY"));
    }
    private AutoConfig(Map<String, String> resolved, List<String> credentials) {
        credentialValues = List.copyOf(credentials);
        sampleRateConfigured = resolved.containsKey("FI_SAMPLE_RATE");
        Map<String, String> normalized = new LinkedHashMap<>(resolved);
        values = Collections.unmodifiableMap(normalized);
        double rate = 1; int limit = 4 * 1024 * 1024;
        try { rate = Double.parseDouble(get("FI_SAMPLE_RATE")); if (!Double.isFinite(rate) || rate < 0 || rate > 1) rate = 1; } catch (Exception ignored) { }
        try { limit = Math.max(0, Integer.parseInt(get("FI_WIRE_MAX_BODY_BYTES"))); } catch (Exception ignored) { }
        sampleRate = rate; maxBodyBytes = limit;
        normalized.put("FI_SAMPLE_RATE", Double.toString(rate)); normalized.put("FI_WIRE_MAX_BODY_BYTES", Integer.toString(limit));
        if (!Set.of("observe", "experiment").contains(get("FI_PROJECT_TYPE"))) normalized.put("FI_PROJECT_TYPE", "observe");
        Set<String> on = new HashSet<>();
        for (String key : HIDE_SWITCHES) if (hideValue(key, get(key))) on.add(key);
        hidden = Set.copyOf(on);
        // The five hide switches the core builder would otherwise read from the environment itself are passed explicitly.
        masking = TraceConfig.builder().hideInputs(hides("FI_HIDE_INPUTS")).hideOutputs(hides("FI_HIDE_OUTPUTS"))
            .hideInputMessages(hides("FI_HIDE_INPUT_MESSAGES")).hideOutputMessages(hides("FI_HIDE_OUTPUT_MESSAGES")).hideErrorDetails(hides("FI_HIDE_ERROR_DETAILS")).build();
    }
    /** Resolve only when creating our provider; the diagnostic 1.0 default is not an explicit rate. */
    Sampler sampler() {
        Map<String, String> sampling = new LinkedHashMap<>(values);
        if (!sampleRateConfigured) sampling.remove("FI_SAMPLE_RATE");
        return TraceConfig.samplerFromEnvironment(sampling);
    }
    private static boolean blankHide(String key, String value) { return key.startsWith("FI_HIDE_") && (value == null || value.isBlank()); }
    /**
     * Reads one hide switch, ignoring case and surrounding spaces: true, 1, yes and on hide; false, 0, no and off show;
     * a blank or missing value is not set. Any other value hides, because a hide switch someone set must never silently
     * do nothing. It is reported once per variable in this JVM, by name and never by value.
     */
    private static boolean hideValue(String key, String value) {
        switch (value == null ? "" : value.strip().toLowerCase(Locale.ROOT)) {
            case "", "false", "0", "no", "off": return false;
            case "true", "1", "yes", "on": return true;
            default:
                if (HIDE_WARNED.add(key)) System.err.println("[traceai-auto] " + key + " has a value that is not recognised, so this content is hidden; use true, 1, yes or on to hide it, or false, 0, no or off to show it");
                return true;
        }
    }
    /** True when the named hide switch (FI_HIDE_*) hides its content. Other switches are read with {@link #flag}. */
    boolean hides(String key) { return hidden.contains(key); }
    static String envKey(String key) { return key.startsWith("FI_") || key.startsWith("OTEL_") ? key : key.equals("debug") ? "FI_AUTO_DEBUG" : "FI_" + key.toUpperCase(Locale.ROOT); }
    static String stripComment(String line) {
        char quote = 0; boolean escaped = false;
        for (int i = 0; i < line.length(); i++) {
            char c = line.charAt(i);
            if (quote == '"') {
                if (escaped) escaped = false;
                else if (c == '\\') escaped = true;
                else if (c == '"') quote = 0;
            } else if (quote == '\'') {
                // TOML literal strings do not interpret backslashes or double quotes.
                if (c == '\'') quote = 0;
            } else if (c == '"' || c == '\'') quote = c;
            else if (c == '#') return line.substring(0, i);
        }
        return line;
    }
    String get(String key) { return values.get(key); }
    /** The resolved FI_ALLOW_INSECURE_HTTP or allow_insecure_http: 1 (or true) leaves out the warning for plaintext http, 0 (or false) refuses it. */
    private String insecureHttp = "";
    /** The ambient OTLP header variables, as the process environment had them. */
    private Map<String, String> ambient = Map.of();
    /** The base URL that FI_TRACES_URL gave, or null when the address comes from another setting. */
    private String tracesUrl;
    /** The approved collector; a refusal names FI_TRACES_URL when the address came from it. */
    ai.traceai.KeyTransport.Target target() { return ai.traceai.TracesUrl.check(get("FI_BASE_URL"), tracesUrl, credentials(), insecureSettings(), false); }
    /** The settings KeyTransport reads FI_ALLOW_INSECURE_HTTP from. */
    Map<String, String> insecureSettings() { return Map.of(ai.traceai.KeyTransport.ALLOW_INSECURE_SETTING, insecureHttp); }
    /**
     * Refuses a target, or ambient OTLP headers, that may not receive the keys. Run once at startup and again before each send.
     * The message names no value.
     */
    void checkKeyTransport() {
        target();
        List<String> keys = new ArrayList<>(credentialValues);
        for (String name : List.of("FI_API_KEY", "FI_SECRET_KEY")) if (get(name) != null) keys.add(get(name));
        ai.traceai.KeyTransport.checkAmbientHeaders(ambient, keys);
    }
    boolean flag(String key) { return "true".equalsIgnoreCase(get(key)); }
    boolean credentials() { return WireCore.truth(get("FI_API_KEY")) && WireCore.truth(get("FI_SECRET_KEY")); }
    boolean enabled(String name) {
        Set<String> allow = names(get("FI_INSTRUMENTATIONS")), deny = names(get("FI_DISABLED_INSTRUMENTATIONS"));
        return !flag("OTEL_SDK_DISABLED") && !deny.contains(name) && (allow.isEmpty() || allow.contains("all") || allow.contains(name));
    }
    static Set<String> names(String text) { return text == null || text.isBlank() ? Set.of() : new HashSet<>(Arrays.asList(text.toLowerCase(Locale.ROOT).replace(" ", "").split(","))); }
    Map<String, String> masked() {
        Map<String, String> copy = new LinkedHashMap<>(values);
        WirePrivacy privacy = new WirePrivacy(Map.of(), this);
        // Structural URL cleanup does not remove credentials echoed in the path.
        copy.replaceAll((k, v) -> PrivacyCatalog.INSTANCE.credentialName(k) ? "<masked>" : privacy.text(k.equals("FI_BASE_URL") ? safeUrl(v) : v));
        return copy;
    }
    /** A plain host name and port, behind any user information: how java.net.URI leaves a host with an underscore. */
    private static final java.util.regex.Pattern PLAIN_HOST = java.util.regex.Pattern.compile("(?:.*@)?([A-Za-z0-9._-]+(?::[0-9]{1,5})?)");
    private static String safeUrl(String value) { try { java.net.URI u = java.net.URI.create(value);
        var plain = PLAIN_HOST.matcher(String.valueOf(u.getRawAuthority()));
        if (u.getHost() == null && u.getRawAuthority() != null && plain.matches()) return new java.net.URI(u.getScheme(), plain.group(1), u.getPath(), null, null).toString();
        return new java.net.URI(u.getScheme(), null, u.getHost(), u.getPort(), u.getPath(), null, null).toString(); } catch (Exception ignored) { return "<invalid URL>"; } }
}
