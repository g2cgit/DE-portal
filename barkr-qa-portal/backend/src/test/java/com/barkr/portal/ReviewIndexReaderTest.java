package com.barkr.portal;

import com.fasterxml.jackson.databind.ObjectMapper;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;
import java.nio.file.*;
import java.util.Set;
import static org.junit.jupiter.api.Assertions.*;

class ReviewIndexReaderTest {
    @TempDir Path temporary;
    final ObjectMapper json = new ObjectMapper();

    private Path fixture() throws Exception {
        var root = json.createObjectNode().put("formatVersion", 2).put("sourceHash", "original").put("findingCount", 12);
        var rows = root.putArray("rows"); var records = root.putArray("records");
        for (int i = 0; i < 23; i++) {
            var field = json.createObjectNode().put("id", "field-" + i).put("editable", i % 2 == 0).put("field", "edition").put("reason", "reason-" + i);
            field.put("status", i % 2 == 0 ? "FAILED" : "PASSED");
            if (i % 2 == 0) field.putArray("checks").addObject().put("nativeKey", "edition").put("nativeIssue", "issue-" + i).put("reason", "reason-" + i);
            if (i % 2 == 0) rows.add(field.deepCopy());
            var record = records.addObject().put("recordId", "record-" + i).put("table", "artwork").put("status", i % 2 == 0 ? "FAILED" : "PASSED");
            record.putArray("fields").add(field);
        }
        Path file = temporary.resolve("index.json"); json.writeValue(file.toFile(), root); return file;
    }

    @Test void pagesVisibleRecordsAndRetainsGlobalCountsWithoutLoadingTheWholeCache() throws Exception {
        Path file = fixture(); byte[] before = Files.readAllBytes(file);
        var reader = new ReviewIndexReader(json);
        var first = reader.page(file, "", 1, "all");
        assertEquals(23, first.path("total").asInt()); assertEquals(10, first.path("records").size());
        assertEquals(12, first.path("editableCount").asInt()); assertEquals(12, first.path("failedRecords").asInt());
        assertEquals(11, first.path("passedRecords").asInt()); assertEquals(5, first.path("rows").size());
        var last = reader.page(file, "", 999, "all");
        assertEquals(3, last.path("page").asInt()); assertEquals(3, last.path("records").size());
        assertEquals("record-20", last.path("records").get(0).path("recordId").asText());
        assertArrayEquals(before, Files.readAllBytes(file));
    }

    @Test void searchAndStatusFiltersPreserveExistingReviewBehavior() throws Exception {
        Path file = fixture(); var reader = new ReviewIndexReader(json);
        var failed = reader.page(file, "", 1, "FAILED"); assertEquals(12, failed.path("total").asInt());
        var search = reader.page(file, "record-22", 1, "all");
        assertEquals(1, search.path("total").asInt()); assertEquals("field-22", search.path("rows").get(0).path("id").asText());
        assertEquals(12, search.path("failedRecords").asInt());
        assertEquals(0, reader.page(file, "missing", 1, "all").path("records").size());
    }

    @Test void correctionLookupReadsOnlyTheRequestedFailedRows() throws Exception {
        var result = new ReviewIndexReader(json).selectedRows(fixture(), Set.of("field-4", "field-22", "field-1"));
        assertEquals(2, result.path("rows").size()); assertEquals("original", result.path("sourceHash").asText());
        assertEquals(12, result.path("editableCount").asInt());
    }

    @Test void persistedByteOffsetsHandleUnicodeAndAreInvalidatedWhenTheCacheChanges() throws Exception {
        Path file = fixture(); var root = (com.fasterxml.jackson.databind.node.ObjectNode) json.readTree(file.toFile());
        ((com.fasterxml.jackson.databind.node.ObjectNode) root.path("records").get(0)).put("recordId", "絵画-café");
        ((com.fasterxml.jackson.databind.node.ObjectNode) root.path("records").get(0).path("fields").get(0)).put("reason", "Artist’s signature\nsecond line");
        json.writerWithDefaultPrettyPrinter().writeValue(file.toFile(), root);
        var reader = new ReviewIndexReader(json);
        assertEquals("絵画-café", reader.page(file, "signature", 1, "all").path("records").get(0).path("recordId").asText());
        var cache = ReviewIndexReader.class.getDeclaredField("CACHE"); cache.setAccessible(true);
        ((java.util.Map<?, ?>) cache.get(null)).clear();
        assertEquals("絵画-café", new ReviewIndexReader(json).page(file, "café", 1, "all").path("records").get(0).path("recordId").asText());
        ((com.fasterxml.jackson.databind.node.ObjectNode) root.path("records").get(0)).put("recordId", "updated-record-with-a-different-size");
        json.writeValue(file.toFile(), root);
        assertEquals(1, new ReviewIndexReader(json).page(file, "updated-record", 1, "all").path("total").asInt());
    }

    @Test void ignoreProjectionsReuseCompactMetadataWithoutMutatingOriginalChecksOrServingStaleCounts() throws Exception {
        Path file = fixture(); byte[] before = Files.readAllBytes(file); var reader = new ReviewIndexReader(json);
        Set<String> ignored = Set.of(IssueIgnoreStore.key("edition", "issue-0"), IssueIgnoreStore.key("edition", "issue-2"));
        var first = reader.page(file, "", 1, "FAILED", record -> IgnoredReview.project(record, ignored), "two-ignored");
        assertEquals(10, first.path("failedRecords").asInt()); assertEquals(2, first.path("ignoredRecords").asInt());
        assertEquals("record-4", first.path("records").get(0).path("recordId").asText());
        var skipped = reader.page(file, "", 1, "IGNORED", record -> IgnoredReview.project(record, ignored), "two-ignored");
        assertEquals(2, skipped.path("records").size()); assertEquals("IGNORED", skipped.path("records").get(0).path("fields").get(0).path("status").asText());
        var restored = reader.page(file, "", 1, "all", null, "restored");
        assertEquals(12, restored.path("failedRecords").asInt()); assertArrayEquals(before, Files.readAllBytes(file));
    }

    @Test void legacyProvenanceSupportsIgnoringWithoutRewritingTheOriginalIndex() throws Exception {
        Path file = fixture(); var root = json.readTree(file.toFile());
        for (var record : root.path("records")) for (var field : record.path("fields")) for (var check : field.path("checks")) {
            ((com.fasterxml.jackson.databind.node.ObjectNode) check).remove(java.util.List.of("nativeKey", "nativeIssue"));
        }
        json.writeValue(file.toFile(), root); byte[] before = Files.readAllBytes(file);
        Path origins = temporary.resolve("legacy-origins-v1.json"); var provenance = json.createObjectNode();
        provenance.putObject("origins").putArray("field-0").addObject().put("reasonHash", MappingService.hash("reason-0".getBytes(java.nio.charset.StandardCharsets.UTF_8)))
            .put("nativeKey", "edition").put("nativeIssue", "issue-0");
        json.writeValue(origins.toFile(), provenance);
        Set<String> ignored = Set.of(IssueIgnoreStore.key("edition", "issue-0"));
        var result = new ReviewIndexReader(json, origins).page(file, "record-0", 1, "all", record -> IgnoredReview.project(record, ignored), "ignored");
        assertEquals(1, result.path("ignoredRecords").asInt()); assertEquals("IGNORED", result.path("records").get(0).path("fields").get(0).path("status").asText());
        assertArrayEquals(before, Files.readAllBytes(file));
    }

    @Test void searchesUseRemainingChecksAfterIgnoreInsteadOfHiddenOriginalReasons() throws Exception {
        Path file = fixture(); var root = json.readTree(file.toFile());
        var field = (com.fasterxml.jackson.databind.node.ObjectNode) root.path("records").get(0).path("fields").get(0);
        field.put("reason", "A type-only error");
        ((com.fasterxml.jackson.databind.node.ObjectNode) field.path("checks").get(0)).put("reason", "A type-only error");
        ((com.fasterxml.jackson.databind.node.ArrayNode) field.path("checks")).addObject().put("nativeKey", "edition").put("nativeIssue", "currency")
            .put("reason", "A currency-only error");
        json.writeValue(file.toFile(), root); var reader = new ReviewIndexReader(json);
        Set<String> ignored = Set.of(IssueIgnoreStore.key("edition", "issue-0"));
        assertEquals(1, reader.page(file, "type-only", 1, "all").path("total").asInt());
        assertEquals(0, reader.page(file, "currency-only", 1, "all").path("total").asInt());
        assertEquals(0, reader.page(file, "type-only", 1, "all", record -> IgnoredReview.project(record, ignored), "ignored").path("total").asInt());
        assertEquals(1, reader.page(file, "currency-only", 1, "all", record -> IgnoredReview.project(record, ignored), "ignored").path("total").asInt());
    }
}
