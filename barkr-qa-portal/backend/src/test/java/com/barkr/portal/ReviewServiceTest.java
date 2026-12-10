package com.barkr.portal;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;
import org.springframework.http.HttpStatus;
import org.springframework.mock.web.MockMultipartFile;
import org.springframework.web.server.ResponseStatusException;

import java.nio.charset.StandardCharsets;
import java.nio.file.*;

import static org.junit.jupiter.api.Assertions.*;

class ReviewServiceTest {
    @TempDir Path temporary;

    @Test void correctionRoundTripPreservesOriginalAndProducesALinkedPassingRun() throws Exception {
        Path portal = Path.of("..").toAbsolutePath().normalize();
        Path python = portal.resolve(".venv/Scripts/python.exe");
        if (!Files.isRegularFile(python)) python = portal.resolve(".venv/bin/python");
        ObjectMapper json = new ObjectMapper();
        QaService qa = new QaService(json, portal.resolve("../barkr-database-qa").normalize().toString(), temporary.toString(), portal.resolve("bridge/qa_bridge.py").toString(), Files.isRegularFile(python) ? python.toString() : "python", 60, 1024);
        try {
            ObjectNode fixture = (ObjectNode) json.readTree(portal.resolve("../sot_checker/examples/watch_valid.json").normalize().toFile()).get(0);
            fixture.put("ID", "invalid-uuid").put("description_block", "Keep me");
            String original = json.createArrayNode().add(fixture).toString();
            ObjectNode parent = qa.create("input", "watch", null, new MockMultipartFile("file", "review_fixture.JSON", "application/json", original.getBytes(StandardCharsets.UTF_8)), 1, false);
            parent = finish(qa, parent.path("id").asText());
            assertEquals("FAILED", parent.path("status").asText(), parent.toPrettyString());
            String id = parent.path("id").asText();
            ReviewService reviews = new ReviewService(qa, json);
            ObjectNode review = reviews.review(id, "", 1);
            assertEquals(1, review.path("editableCount").asInt());
            assertEquals(1, review.path("records").size());
            assertEquals("FAILED", review.path("records").get(0).path("status").asText());
            assertEquals(fixture.size(), review.path("records").get(0).path("fields").size());
            assertEquals(0, reviews.review(id, "", 1, "PASSED").path("total").asInt());
            String field = review.path("rows").get(0).path("id").asText();
            assertFalse(review.path("rows").get(0).has("pointer"));
            ObjectNode request = json.createObjectNode().put("version", 0);
            request.putArray("changes").addObject().put("id", field).put("value", "98400d17-6635-4dd7-9874-df79128ad251");
            assertEquals(1, reviews.save(id, request).path("version").asInt());
            assertEquals(original, Files.readString(temporary.resolve(id).resolve("input/review_fixture.JSON")));
            assertEquals("Keep me", json.readTree(reviews.correctedFile(id).toFile()).get(0).path("description_block").asText());
            assertEquals("FAILED", qa.getRun(id).path("status").asText());
            Path oldIndex = temporary.resolve(id).resolve("review/index.json");
            ObjectNode cached = (ObjectNode) json.readTree(oldIndex.toFile());
            cached.remove("formatVersion"); cached.remove("records");
            json.writeValue(oldIndex.toFile(), cached);
            ObjectNode migrated = reviews.review(id, "", 1);
            assertEquals(1, migrated.path("version").asInt());
            assertEquals("98400d17-6635-4dd7-9874-df79128ad251", migrated.path("rows").get(0).path("correctionValue").asText());

            var conflict = assertThrows(ResponseStatusException.class, () -> reviews.save(id, request));
            assertEquals(HttpStatus.CONFLICT, conflict.getStatusCode());
            ObjectNode invalid = json.createObjectNode().put("version", 1);
            String passingId = null;
            for (var column : review.path("records").get(0).path("fields")) if (column.path("status").asText().equals("PASSED")) passingId = column.path("id").asText();
            assertNotNull(passingId);
            invalid.putArray("changes").addObject().put("id", passingId).put("value", "tamper");
            assertEquals(HttpStatus.BAD_REQUEST, assertThrows(ResponseStatusException.class, () -> reviews.save(id, invalid)).getStatusCode());

            ObjectNode child = reviews.rerun(id, 1);
            assertEquals(id, child.path("parentRunId").asText());
            assertEquals("review_fixture.JSON", child.path("filename").asText());
            assertEquals(2, child.path("attempt").asInt());
            assertEquals(1, child.path("limit").asInt());
            child = finish(qa, child.path("id").asText());
            assertEquals("PASSED", child.path("status").asText(), child.toPrettyString());
            assertEquals("PASSED", reviews.review(child.path("id").asText(), "", 1).path("records").get(0).path("status").asText());
            assertEquals(2, qa.listRuns().size());
            ObjectNode saved = reviews.review(id, "", 1);
            assertEquals(1, saved.path("version").asInt());
            assertEquals("invalid-uuid", saved.path("history").get(0).path("changes").get(0).path("before").asText());
        } finally { qa.close(); }
    }

    private static ObjectNode finish(QaService qa, String id) throws Exception {
        for (int attempt = 0; attempt < 300; attempt++) {
            ObjectNode run = qa.getRun(id);
            if (QaService.TERMINAL.contains(run.path("status").asText()) && qa.health().path("activeRun").isNull()) return run;
            Thread.sleep(100);
        }
        throw new AssertionError("QA execution did not finish: " + qa.getRun(id));
    }

    @Test void decimalTextPreservesFloatValuesInCorrectedJsonAndPassesTheSotRerun() throws Exception {
        Path portal = Path.of("..").toAbsolutePath().normalize(), python = portal.resolve(".venv/Scripts/python.exe");
        if (!Files.isRegularFile(python)) python = portal.resolve(".venv/bin/python");
        ObjectMapper json = new ObjectMapper();
        QaService qa = new QaService(json, portal.resolve("../barkr-database-qa").normalize().toString(), temporary.toString(), portal.resolve("bridge/qa_bridge.py").toString(), python.toString(), 60, 1024);
        try {
            ObjectNode fixture = (ObjectNode) json.readTree(portal.resolve("../sot_checker/examples/watch_valid.json").normalize().toFile()).get(0);
            ObjectNode price = (ObjectNode) fixture.path("asset_price").get(0); int amount = price.path("amount").asInt(); price.put("amount", amount);
            byte[] source = json.createArrayNode().add(fixture).toString().getBytes(StandardCharsets.UTF_8);
            String id = qa.create("input", "watch", null, new MockMultipartFile("file", "decimal.json", "application/json", source), 1, false).path("id").asText();
            assertEquals("FAILED", finish(qa,id).path("status").asText());
            ReviewService service = new ReviewService(qa,json); ObjectNode review = service.review(id,"",1);
            com.fasterxml.jackson.databind.JsonNode finding = null;
            for (var row : review.path("rows")) if (row.path("field").asText().equals("asset_price[0].amount")) finding = row;
            assertNotNull(finding);
            ObjectNode request = json.createObjectNode().put("version",0);
            request.putArray("changes").addObject().put("id",finding.path("id").asText()).put("value",amount).put("numberText",amount+".0");
            service.save(id,request);
            var corrected = json.readTree(service.correctedFile(id).toFile()).get(0).path("asset_price").get(0).path("amount");
            assertTrue(corrected.isFloatingPointNumber());assertEquals((double)amount,corrected.asDouble());
            assertArrayEquals(source,Files.readAllBytes(temporary.resolve(id).resolve("input/decimal.json")));
            var saved = service.review(id,"",1);
            for(var row:saved.path("rows")) if(row.path("field").asText().equals("asset_price[0].amount")) assertEquals(amount+".0",row.path("correctionNumberText").asText());
            String child = service.rerun(id,1).path("id").asText(); assertEquals("PASSED",finish(qa,child).path("status").asText());
        } finally { qa.close(); }
    }
}
