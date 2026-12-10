package com.barkr.portal;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;
import org.springframework.mock.web.MockMultipartFile;
import java.nio.charset.StandardCharsets;
import java.nio.file.*;
import static org.junit.jupiter.api.Assertions.*;

class IgnoreIntegrationTest {
    @TempDir Path runtime;
    final ObjectMapper json = new ObjectMapper();

    @Test void ignoreAndRestoreSynchronizeNativePreviewExportsAndLegacyRowReviews() throws Exception {
        Path portal = Path.of("..").toAbsolutePath().normalize(), project = portal.resolve("../barkr-database-qa").normalize();
        Path python = portal.resolve(".venv/Scripts/python.exe"); if (!Files.isRegularFile(python)) python = portal.resolve(".venv/bin/python");
        QaService qa = new QaService(json, project.toString(), runtime.toString(), portal.resolve("bridge/qa_bridge.py").toString(), python.toString(), 60, 1024);
        try {
            ObjectNode record = (ObjectNode) json.readTree(portal.resolve("../sot_checker/examples/watch_valid.json").normalize().toFile()).get(0);
            record.put("ID", "invalid-id"); byte[] input = json.createArrayNode().add(record).toString().getBytes(StandardCharsets.UTF_8);
            String id = qa.create("input", "watch", null, new MockMultipartFile("file", "ignored.JSON", "application/json", input), 1, false).path("id").asText();
            for (int i = 0; i < 300; i++) { if (QaService.TERMINAL.contains(qa.getRun(id).path("status").asText()) && qa.health().path("activeRun").isNull()) break; Thread.sleep(100); }
            assertEquals("FAILED", qa.getRun(id).path("status").asText());
            Path evidence = runtime.resolve(id).resolve("artifacts/evidence.json");
            ObjectNode oldEvidence = (ObjectNode) json.readTree(evidence.toFile());
            for (var issue : oldEvidence.path("issues")) ((ObjectNode) issue).remove(java.util.List.of("native_key", "native_issue"));
            json.writeValue(evidence.toFile(), oldEvidence); // Exercise migration of reports produced before Ignore existed.
            var report = qa.reports().stream().filter(item -> item.path("runId").asText().equals(id) && item.path("type").asText().equals("QA JSON report")).findFirst().orElseThrow();
            String reportId = report.path("id").asText(); var preview = qa.preview(reportId, 0);
            assertEquals(1, preview.path("totalRows").asInt());
            Path originalReport = runtime.resolve(id).resolve("artifacts/sot_report_original_issues.json"); byte[] original = Files.readAllBytes(originalReport);
            ReviewService reviews = new ReviewService(qa, json); assertEquals(1, reviews.review(id, "", 1).path("failedRecords").asInt());
            ObjectNode decision = json.createObjectNode().put("sourceVersion", preview.path("sourceVersion").asText()).put("ignored", true).put("page", 0);
            assertEquals(0, qa.ignoreFinding(reportId, 0, decision).path("totalRows").asInt());
            var after = reviews.review(id, "", 1);
            assertEquals(0, after.path("failedRecords").asInt()); assertEquals(1, after.path("ignoredRecords").asInt());
            assertEquals("IGNORED", after.path("records").get(0).path("status").asText()); assertEquals(0, after.path("rows").size());
            assertEquals(1, qa.preview(reportId, 0, true).path("totalRows").asInt());
            assertEquals(0, json.readTree(qa.jsonReportPath(reportId).toFile()).size());
            assertEquals("problematic_key,issue,affected_ids\r\n", Files.readString(qa.reportPath(reportId)));
            assertEquals("FAILED", qa.getRun(id).path("status").asText(), "Review decisions do not rewrite the original execution outcome");
            decision.put("ignored", false);
            assertEquals(1, qa.ignoreFinding(reportId, 0, decision).path("totalRows").asInt());
            assertEquals(1, reviews.review(id, "", 1).path("failedRecords").asInt());
            assertArrayEquals(original, Files.readAllBytes(originalReport)); assertArrayEquals(input, Files.readAllBytes(runtime.resolve(id).resolve("input/ignored.JSON")));
        } finally { qa.close(); }
    }
}
