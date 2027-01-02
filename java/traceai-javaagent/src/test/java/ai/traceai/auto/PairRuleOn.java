package ai.traceai.auto;

import org.junit.jupiter.api.extension.AfterEachCallback;
import org.junit.jupiter.api.extension.BeforeEachCallback;
import org.junit.jupiter.api.extension.ExtensionContext;

/** Runs a test, or each test of a class, with the credential pair rule on for exported texts, and turns the rule off again after it. */
final class PairRuleOn implements BeforeEachCallback, AfterEachCallback {
    @Override public void beforeEach(ExtensionContext context) { CredentialPairs.setEnabledForTests(true); }
    @Override public void afterEach(ExtensionContext context) { CredentialPairs.setEnabledForTests(false); }
}
