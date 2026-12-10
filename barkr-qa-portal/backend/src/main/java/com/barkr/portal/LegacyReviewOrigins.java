package com.barkr.portal;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.fasterxml.jackson.core.JsonToken;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.*;
import java.util.*;

/** Small provenance upgrade; the original multi-gigabyte review cache remains untouched. */
final class LegacyReviewOrigins {
    private record Origin(String reasonHash, String nativeKey, String nativeIssue) {}
    private static final Map<String, Map<String, List<Origin>>> CACHE = new LinkedHashMap<>(4, .75f, true);
    private final Map<String, List<Origin>> origins;
    final String version;
    LegacyReviewOrigins(ObjectMapper json, Path path) throws IOException {
        if (path != null && Files.isRegularFile(path)) {
            var attributes = Files.readAttributes(path, java.nio.file.attribute.BasicFileAttributes.class);
            version = path.toAbsolutePath().normalize() + ":" + attributes.size() + ":" + attributes.lastModifiedTime();
            synchronized (CACHE) {
                Map<String, List<Origin>> found = CACHE.get(version);
                if (found == null) {
                    found = new HashMap<>(); Map<String, String> pool = new HashMap<>();
                    try (var parser = json.getFactory().createParser(path.toFile())) {
                        parser.nextToken();
                        while (parser.nextToken() != JsonToken.END_OBJECT) {
                            String key = parser.currentName(); parser.nextToken();
                            if (!key.equals("origins")) { parser.skipChildren(); continue; }
                            while (parser.nextToken() != JsonToken.END_OBJECT) {
                                String field = parser.currentName(); parser.nextToken(); JsonNode entries = json.readTree(parser);
                                List<Origin> values = new ArrayList<>();
                                for (JsonNode entry : entries) values.add(new Origin(pooled(pool, entry.path("reasonHash").asText()), pooled(pool, entry.path("nativeKey").asText()), pooled(pool, entry.path("nativeIssue").asText())));
                                found.put(field, List.copyOf(values));
                            }
                        }
                    }
                    CACHE.put(version, found); while (CACHE.size() > 2) CACHE.remove(CACHE.keySet().iterator().next());
                }
                origins = found;
            }
        } else { version = "none"; origins = Map.of(); }
    }
    private static String pooled(Map<String, String> pool, String value) { return pool.computeIfAbsent(value, key -> key); }
    ObjectNode attach(ObjectNode record) {
        for (JsonNode field : record.path("fields")) {
            List<Origin> candidates = origins.get(field.path("id").asText());
            if (candidates == null) continue;
            Set<Integer> consumed = new HashSet<>();
            for (JsonNode check : field.path("checks")) {
                if (check.hasNonNull("nativeKey")) continue;
                String reason = MappingService.hash(check.path("reason").asText().getBytes(StandardCharsets.UTF_8));
                for (int i = 0; i < candidates.size(); i++) if (!consumed.contains(i) && candidates.get(i).reasonHash.equals(reason)) {
                    ((ObjectNode) check).put("nativeKey", candidates.get(i).nativeKey);
                    ((ObjectNode) check).put("nativeIssue", candidates.get(i).nativeIssue); consumed.add(i); break;
                }
            }
        }
        return record;
    }
}
