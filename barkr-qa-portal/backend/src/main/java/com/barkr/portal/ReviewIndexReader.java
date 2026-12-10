package com.barkr.portal;

import com.fasterxml.jackson.core.JsonParser;
import com.fasterxml.jackson.core.JsonToken;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import java.io.*;
import java.nio.channels.Channels;
import java.nio.channels.FileChannel;
import java.nio.charset.StandardCharsets;
import java.nio.file.*;
import java.nio.file.attribute.BasicFileAttributes;
import java.util.*;
import java.util.concurrent.ConcurrentHashMap;
import java.util.function.UnaryOperator;
import java.util.zip.GZIPInputStream;
import java.util.zip.GZIPOutputStream;

/** Persistent byte offsets: page reads deserialize only ten records, never the entire review. */
final class ReviewIndexReader {
    private static final Map<Path, Object> LOCKS = new ConcurrentHashMap<>();
    private static final Map<String, Index> CACHE = new LinkedHashMap<>(8, .75f, true);
    private final ObjectMapper json;
    private final LegacyReviewOrigins origins;
    private record RecordRef(long offset, ObjectNode compact) {}
    private record View(String status, int active, int ignored) {}
    private static final class Index {
        ObjectNode metadata;
        int editable;
        Map<String, Long> rows = new LinkedHashMap<>();
        List<RecordRef> records = new ArrayList<>();
        Path search;
        Map<String, List<View>> views = new LinkedHashMap<>(8, .75f, true);
    }
    ReviewIndexReader(ObjectMapper json) { this.json = json; this.origins = null; }
    ReviewIndexReader(ObjectMapper json, Path originsFile) throws IOException { this.json = json; this.origins = new LegacyReviewOrigins(json, originsFile); }

    ObjectNode metadata(Path file) throws IOException {
        ObjectNode result = json.createObjectNode();
        try (JsonParser parser = json.getFactory().createParser(file.toFile())) {
            if (parser.nextToken() != JsonToken.START_OBJECT) throw new IOException("Invalid review cache.");
            while (parser.nextToken() != JsonToken.END_OBJECT) {
                String key = parser.currentName(); parser.nextToken();
                if (Set.of("formatVersion", "sourceHash", "findingCount").contains(key)) result.set(key, json.readTree(parser));
                else parser.skipChildren();
                if (result.has("formatVersion") && result.has("sourceHash") && result.has("findingCount")) break;
            }
        }
        return result;
    }
    private String version(Path file) throws IOException {
        BasicFileAttributes attributes = Files.readAttributes(file, BasicFileAttributes.class);
        return file.toAbsolutePath().normalize() + ":" + attributes.size() + ":" + attributes.lastModifiedTime() + ":" + attributes.fileKey() + ":" + (origins == null ? "none" : origins.version);
    }
    private Index index(Path file) throws IOException {
        String version = version(file);
        synchronized (CACHE) { Index found = CACHE.get(version); if (found != null) return found; }
        synchronized (LOCKS.computeIfAbsent(file.toAbsolutePath().normalize(), ignored -> new Object())) {
            synchronized (CACHE) { Index found = CACHE.get(version); if (found != null) return found; }
            String key = UUID.nameUUIDFromBytes(version.getBytes(StandardCharsets.UTF_8)).toString();
            Path header = file.resolveSibling("page-index-v3-" + key + ".json.gz");
            Path search = file.resolveSibling("page-search-v3-" + key + ".jsonl.gz");
            Index value = null;
            if (Files.isRegularFile(header) && Files.isRegularFile(search)) {
                try (InputStream input = new GZIPInputStream(Files.newInputStream(header))) { value = decode(json.readTree(input), search); }
                catch (IOException | RuntimeException ignored) { /* Rebuild an incomplete derived index. */ }
            }
            if (value == null) value = build(file, version, header, search);
            synchronized (CACHE) { CACHE.put(version, value); while (CACHE.size() > 4) CACHE.remove(CACHE.keySet().iterator().next()); }
            return value;
        }
    }
    private Index decode(JsonNode root, Path search) throws IOException {
        if (root.path("version").asInt() != 3 || !root.path("records").isArray() || !root.path("rows").isObject()) throw new IOException("Invalid page index.");
        Index result = new Index(); result.search = search; result.metadata = (ObjectNode) root.path("metadata"); result.editable = root.path("editableCount").asInt();
        root.path("rows").properties().forEach(entry -> result.rows.put(entry.getKey(), entry.getValue().asLong()));
        for (JsonNode record : root.path("records")) result.records.add(new RecordRef(record.path("offset").asLong(), (ObjectNode) record.path("compact")));
        return result;
    }
    private Index build(Path file, String version, Path header, Path search) throws IOException {
        Index result = new Index(); result.metadata = metadata(file); result.search = search;
        Path tempSearch = Files.createTempFile(file.getParent(), ".review-search-", ".tmp");
        Path tempHeader = Files.createTempFile(file.getParent(), ".review-pages-", ".tmp");
        try {
            try (BufferedWriter output = new BufferedWriter(new OutputStreamWriter(new GZIPOutputStream(Files.newOutputStream(tempSearch)), StandardCharsets.UTF_8));
                 JsonParser parser = json.getFactory().createParser(file.toFile())) {
                if (parser.nextToken() != JsonToken.START_OBJECT) throw new IOException("Invalid review cache.");
                while (parser.nextToken() != JsonToken.END_OBJECT) {
                    String key = parser.currentName(); parser.nextToken();
                    if (key.equals("rows") && parser.currentToken() == JsonToken.START_ARRAY) {
                        while (parser.nextToken() != JsonToken.END_ARRAY) {
                            long offset = parser.currentTokenLocation().getByteOffset(); String id = null; boolean editable = false;
                            if (parser.currentToken() != JsonToken.START_OBJECT) throw new IOException("Invalid finding.");
                            while (parser.nextToken() != JsonToken.END_OBJECT) {
                                String field = parser.currentName(); parser.nextToken();
                                if (field.equals("id")) id = parser.getValueAsString();
                                else if (field.equals("editable")) editable = parser.getValueAsBoolean();
                                else parser.skipChildren();
                            }
                            if (id != null) result.rows.put(id, offset); if (editable) result.editable++;
                        }
                    } else if (key.equals("records") && parser.currentToken() == JsonToken.START_ARRAY) {
                        while (parser.nextToken() != JsonToken.END_ARRAY) {
                            long offset = parser.currentTokenLocation().getByteOffset();
                            ObjectNode record = json.readTree(parser); if (origins != null) origins.attach(record);
                            result.records.add(new RecordRef(offset, compact(record)));
                            output.write(json.writeValueAsString(searchable(record))); output.newLine();
                        }
                    } else parser.skipChildren();
                }
            }
            if (!version.equals(version(file))) throw new IOException("Review cache changed during indexing. Retry the review.");
            ObjectNode root = json.createObjectNode().put("version", 3).put("editableCount", result.editable); root.set("metadata", result.metadata);
            ObjectNode rows = root.putObject("rows"); result.rows.forEach(rows::put); ArrayNode records = root.putArray("records");
            for (RecordRef record : result.records) records.addObject().put("offset", record.offset).set("compact", record.compact);
            try (OutputStream output = new GZIPOutputStream(Files.newOutputStream(tempHeader))) { json.writeValue(output, root); }
            replace(tempSearch, search); replace(tempHeader, header);
            return result;
        } finally { Files.deleteIfExists(tempSearch); Files.deleteIfExists(tempHeader); }
    }
    private void replace(Path from, Path to) throws IOException {
        try { Files.move(from, to, StandardCopyOption.REPLACE_EXISTING, StandardCopyOption.ATOMIC_MOVE); }
        catch (AtomicMoveNotSupportedException e) { Files.move(from, to, StandardCopyOption.REPLACE_EXISTING); }
    }
    private ObjectNode compact(ObjectNode record) {
        ObjectNode result = json.createObjectNode().put("status", record.path("status").asText());
        result.put("activeFindingCount", record.path("activeFindingCount").asInt()).put("ignoredFindingCount", record.path("ignoredFindingCount").asInt());
        ArrayNode fields = result.putArray("fields");
        int passed = 0;
        for (JsonNode field : record.path("fields")) {
            String status = field.path("status").asText();
            if (status.equals("PASSED")) passed++;
            if (!status.equals("FAILED") && !status.equals("IGNORED")) continue;
            ObjectNode copy = fields.addObject().put("field", field.path("field").asText()).put("sourceColumn", field.path("sourceColumn").asText(field.path("field").asText()))
                .put("status", field.path("status").asText()).put("reason", field.path("reason").asText().startsWith("Contains a failed value:") ? "Contains a failed value:" : "");
            ArrayNode checks = copy.putArray("checks");
            for (JsonNode check : field.path("checks")) {
                ObjectNode value = checks.addObject();
                if (check.hasNonNull("nativeKey") && check.hasNonNull("nativeIssue")) value.put("ignoreKey", IssueIgnoreStore.key(check.path("nativeKey").asText(), check.path("nativeIssue").asText()));
            }
        }
        result.put("basePassedCount", passed);
        return result;
    }
    private ObjectNode read(Path file, long offset) throws IOException {
        try (FileChannel channel = FileChannel.open(file, StandardOpenOption.READ)) {
            channel.position(offset);
            try (JsonParser parser = json.getFactory().createParser(Channels.newInputStream(channel))) { return json.readTree(parser); }
        }
    }
    private ObjectNode searchable(ObjectNode record) {
        ObjectNode result = json.createObjectNode().put("recordId", record.path("recordId").asText()).put("table", record.path("table").asText());
        ArrayNode fields = result.putArray("fields");
        for (JsonNode field : record.path("fields")) {
            ObjectNode copy = fields.addObject().put("field", field.path("field").asText()).put("sourceColumn", field.path("sourceColumn").asText(field.path("field").asText()))
                .put("status", field.path("status").asText()).put("reason", field.path("reason").asText());
            ArrayNode checks = copy.putArray("checks");
            for (JsonNode check : field.path("checks")) {
                ObjectNode value = checks.addObject().put("reason", check.path("reason").asText());
                if (check.hasNonNull("nativeKey") && check.hasNonNull("nativeIssue")) value.put("ignoreKey", IssueIgnoreStore.key(check.path("nativeKey").asText(), check.path("nativeIssue").asText()));
            }
        }
        return result;
    }
    private String searchText(ObjectNode record) {
        StringBuilder text = new StringBuilder(record.path("recordId").asText()).append(' ').append(record.path("table").asText());
        for (JsonNode field : record.path("fields")) text.append(' ').append(field.path("field").asText()).append(' ').append(field.path("reason").asText());
        return text.toString().toLowerCase(Locale.ROOT);
    }
    ObjectNode selectedRows(Path file, Set<String> wanted) throws IOException {
        Index index = index(file); ObjectNode result = index.metadata.deepCopy(); ArrayNode rows = result.putArray("rows");
        for (var entry : index.rows.entrySet()) if (wanted.contains(entry.getKey())) rows.add(read(file, entry.getValue()));
        return result.put("editableCount", index.editable);
    }
    ObjectNode page(Path file, String query, int requested, String status) throws IOException { return page(file, query, requested, status, null); }
    ObjectNode page(Path file, String query, int requested, String status, UnaryOperator<ObjectNode> projection) throws IOException { return page(file, query, requested, status, projection, null); }
    ObjectNode page(Path file, String query, int requested, String status, UnaryOperator<ObjectNode> projection, String projectionKey) throws IOException {
        Index index = index(file); List<View> views = null;
        if (projectionKey != null) synchronized (index.views) { views = index.views.get(projectionKey); }
        if (views == null) {
            views = new ArrayList<>(index.records.size());
            for (RecordRef ref : index.records) {
                ObjectNode record = projection == null ? ref.compact : projection.apply(ref.compact.deepCopy());
                views.add(new View(record.path("status").asText(), record.path("activeFindingCount").asInt(), record.path("ignoredFindingCount").asInt()));
            }
            if (projectionKey != null) synchronized (index.views) { index.views.put(projectionKey, views); while (index.views.size() > 8) index.views.remove(index.views.keySet().iterator().next()); }
        }
        String search = query == null ? "" : query.toLowerCase(Locale.ROOT).trim();
        List<Integer> matching = new ArrayList<>(); int passed = 0, failed = 0, unchecked = 0, ignored = 0, activeFindings = 0, ignoredFindings = 0;
        BufferedReader input = search.isEmpty() ? null : new BufferedReader(new InputStreamReader(new GZIPInputStream(Files.newInputStream(index.search)), StandardCharsets.UTF_8));
        try {
            for (int i = 0; i < views.size(); i++) {
                View view = views.get(i); String text = input == null ? null : input.readLine();
                if (input != null && text == null) throw new IOException("Incomplete review search index.");
                switch (view.status) { case "PASSED" -> passed++; case "FAILED" -> failed++; case "IGNORED" -> ignored++; default -> unchecked++; }
                activeFindings += view.active; ignoredFindings += view.ignored;
                if (!status.equals("all") && !status.equals(view.status)) continue;
                if (text != null) {
                    ObjectNode searchable = (ObjectNode) json.readTree(text);
                    if (projection != null) searchable = projection.apply(searchable);
                    if (!searchText(searchable).contains(search)) continue;
                }
                matching.add(i);
            }
        } finally { if (input != null) input.close(); }
        int pages = Math.max(1, (matching.size() + 9) / 10), page = Math.min(Math.max(1, requested), pages);
        ObjectNode result = index.metadata.deepCopy(); ArrayNode records = result.putArray("records"), rows = result.putArray("rows");
        for (int i = (page - 1) * 10; i < Math.min(page * 10, matching.size()); i++) {
            ObjectNode record = read(file, index.records.get(matching.get(i)).offset); if (origins != null) origins.attach(record);
            if (projection != null) record = projection.apply(record); records.add(record);
            for (JsonNode field : record.path("fields")) if (index.rows.containsKey(field.path("id").asText())) rows.add(field);
        }
        if (projection != null) result.put("findingCount", activeFindings);
        return result.put("editableCount", index.editable).put("total", matching.size()).put("page", page).put("pages", pages)
            .put("passedRecords", passed).put("failedRecords", failed).put("uncheckedRecords", unchecked).put("ignoredRecords", ignored).put("ignoredFindingCount", ignoredFindings);
    }
}
