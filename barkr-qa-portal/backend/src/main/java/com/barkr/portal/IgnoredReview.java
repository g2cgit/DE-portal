package com.barkr.portal;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import java.util.*;

final class IgnoredReview {
    static ObjectNode project(ObjectNode record, Set<String> ignored) {
        if (ignored.isEmpty()) return record;
        int activeChecks = 0, ignoredChecks = 0;
        for (JsonNode node : record.path("fields")) {
            ObjectNode field = (ObjectNode) node;
            if (!field.path("status").asText().equals("FAILED") || field.path("checks").isEmpty()) continue;
            ArrayNode active = field.arrayNode(), suppressed = field.arrayNode();
            for (JsonNode check : field.path("checks")) {
                boolean skip = check.hasNonNull("ignoreKey") ? ignored.contains(check.path("ignoreKey").asText()) : check.hasNonNull("nativeKey") && check.hasNonNull("nativeIssue") && ignored.contains(IssueIgnoreStore.key(check.path("nativeKey").asText(), check.path("nativeIssue").asText()));
                (skip ? suppressed : active).add(check);
            }
            activeChecks += active.size(); ignoredChecks += suppressed.size();
            if (suppressed.isEmpty()) continue;
            field.set("checks", active); field.set("ignoredChecks", suppressed);
            if (active.isEmpty()) field.put("status", "IGNORED").put("reason", "");
            else { field.put("reason", active.get(0).path("reason").asText()); field.set("expectedValue", active.get(0).path("expected")); }
        }
        // Nested value containers reflect only their remaining failed descendants.
        for (JsonNode node : record.path("fields")) {
            ObjectNode field = (ObjectNode) node;
            if (!field.path("reason").asText().startsWith("Contains a failed value:")) continue;
            String parent = field.path("sourceColumn").asText(field.path("field").asText());
            List<String> remaining = new ArrayList<>(); boolean suppressed = false;
            for (JsonNode child : record.path("fields")) {
                String name = child.path("field").asText();
                if (!name.startsWith(parent + "[") && !name.startsWith(parent + ".")) continue;
                if (child.path("status").asText().equals("FAILED")) remaining.add(name);
                if (child.path("status").asText().equals("IGNORED")) suppressed = true;
            }
            if (remaining.isEmpty() && suppressed) field.put("status", "IGNORED").put("reason", "");
            else if (!remaining.isEmpty()) field.put("reason", "Contains a failed value: " + String.join(", ", remaining));
        }
        int failed = 0, passed = record.path("basePassedCount").asInt(), skipped = 0;
        for (JsonNode field : record.path("fields")) switch (field.path("status").asText()) { case "FAILED" -> failed++; case "PASSED" -> passed++; case "IGNORED" -> skipped++; }
        record.put("failedCount", failed).put("passedCount", passed).put("ignoredCount", skipped).put("activeFindingCount", activeChecks).put("ignoredFindingCount", ignoredChecks);
        record.put("status", failed > 0 ? "FAILED" : skipped > 0 ? "IGNORED" : passed > 0 ? "PASSED" : "NOT_CHECKED");
        return record;
    }
}
