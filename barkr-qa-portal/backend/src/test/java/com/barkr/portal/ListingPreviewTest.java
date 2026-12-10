package com.barkr.portal;

import com.fasterxml.jackson.databind.ObjectMapper;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;
import org.springframework.web.server.ResponseStatusException;
import java.io.ByteArrayInputStream;
import java.nio.charset.StandardCharsets;
import java.nio.file.*;
import static org.junit.jupiter.api.Assertions.*;

class ListingPreviewTest {
    @TempDir Path temporary;
    final ObjectMapper json = new ObjectMapper();

    @Test void previewsAcrossPagesSearchesAndValidatesExactRowsWithDuplicateIds() throws Exception {
        var service = new ListingPreview(json, temporary);
        var records = json.createArrayNode();
        for (int n = 1; n <= 61; n++) records.addObject().put("ID", "same-id").put("asset_type", n == 2 ? "Watch" : "Trading Cards").put("card_name", "Listing " + n);
        byte[] original = json.writeValueAsBytes(records);
        String id = service.stage("metadata.json", new ByteArrayInputStream(original)).path("previewId").asText();
        var page = service.page(id, "card", "", 2);
        assertEquals(60, page.path("matchingRecords").asInt());
        assertEquals(3, page.path("pages").asInt());
        assertEquals(27, page.path("rows").get(0).path("rowNumber").asInt());
        assertEquals(1, service.page(id, "card", "Listing 61", 1).path("matchingRecords").asInt());
        assertEquals("[1,27,61]", service.validateRows(id, "card", "[61,1,27]").toString());
        assertArrayEquals(original, Files.readAllBytes(service.source(id)));
        assertThrows(ResponseStatusException.class, () -> service.validateRows(id, "card", "[2]"));
        for (String invalid : new String[]{"[]", "[62]", "[0]", "[1,1]", "[true]", "[1.5]", "{}", "null", "[9999999999999]"}) {
            assertThrows(ResponseStatusException.class, () -> service.validateRows(id, "all", invalid), invalid);
        }
        service.remove(id);
        assertThrows(ResponseStatusException.class, () -> service.metadata(id));
        assertThrows(ResponseStatusException.class, () -> service.remove("../../outside"));
    }

    @Test void rejectsInvalidOrEmptyUploadsBeforeTheyCanBeLoaded() throws Exception {
        var service = new ListingPreview(json, temporary);
        for (String invalid : new String[]{"[]", "{broken", "[{\"ID\":\"one\"},null]", "{} {}", "[{}", "null"}) {
            assertThrows(ResponseStatusException.class, () -> service.stage("input.json", new ByteArrayInputStream(invalid.getBytes(StandardCharsets.UTF_8))), invalid);
        }
    }

    @Test void acceptsSingleObjectAndMissingAssetWhenAnAssetIsSelected() throws Exception {
        var service = new ListingPreview(json, temporary);
        String id = service.stage("watch.json", new ByteArrayInputStream("{\"ID\":\"one\"}".getBytes(StandardCharsets.UTF_8))).path("previewId").asText();
        assertEquals(1, service.page(id, "watch", "", 1).path("matchingRecords").asInt());
        assertEquals("[1]", service.validateRows(id, "watch", "[1]").toString());
    }
}
