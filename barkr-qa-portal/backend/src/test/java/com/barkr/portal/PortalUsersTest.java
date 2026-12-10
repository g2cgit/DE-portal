package com.barkr.portal;

import com.fasterxml.jackson.databind.ObjectMapper;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;
import org.springframework.web.server.ResponseStatusException;
import java.nio.file.Files;
import java.nio.file.Path;
import static org.junit.jupiter.api.Assertions.*;

class PortalUsersTest {
    @TempDir Path directory;
    final ObjectMapper json = new ObjectMapper();
    @Test void setupRequiresTheLocalKeyAndOnlyCreatesOneAdminWithAHashedPassword() throws Exception {
        PortalUsers users = new PortalUsers(json, directory.toString());
        String key = Files.readString(directory.resolve("auth/setup-token.txt"));
        var body = json.createObjectNode().put("setupToken", "wrong").put("username", "Owner").put("password", "A-private-password-123").put("role", "QA");
        assertEquals(403, assertThrows(ResponseStatusException.class, () -> users.setup(body)).getStatusCode().value());
        assertTrue(users.setupRequired());
        body.put("setupToken", key);
        assertEquals("ADMIN", users.setup(body).path("role").asText());
        assertFalse(users.setupRequired()); assertFalse(Files.exists(directory.resolve("auth/setup-token.txt")));
        assertThrows(ResponseStatusException.class, () -> users.setup(body));
        PortalUsers restored = new PortalUsers(json, directory.toString());
        var user = restored.loadUserByUsername("OWNER");
        assertTrue(restored.passwordEncoder().matches("A-private-password-123", user.getPassword()));
        assertFalse(restored.list().toString().contains("password"));
        assertFalse(Files.readString(directory.resolve("auth/users.json")).contains("A-private-password-123"));
    }
    @Test void invalidAccountsAndRemovingTheLastAdminAreRejected() throws Exception {
        PortalUsers users = new PortalUsers(json, directory.toString());
        users.setup(json.createObjectNode().put("setupToken", Files.readString(directory.resolve("auth/setup-token.txt"))).put("username", "admin").put("password", "A-private-password-123"));
        var body = json.createObjectNode().put("username", "qa.user").put("password", "short").put("role", "QA");
        assertThrows(ResponseStatusException.class, () -> users.create(body, "admin"));
        body.put("password", "A-private-password-123").put("role", "SUPERUSER");
        assertThrows(ResponseStatusException.class, () -> users.create(body, "admin"));
        body.put("role", "QA"); users.create(body, "admin");
        assertThrows(ResponseStatusException.class, () -> users.create(body, "admin"));
        for (var update : new boolean[]{true, false}) {
            var change = json.createObjectNode().put("role", "QA").put("enabled", update);
            assertThrows(ResponseStatusException.class, () -> users.update("admin", change, "admin"));
        }
        assertEquals("ADMIN", users.publicUser("admin").path("role").asText());
        users.update("qa.user", json.createObjectNode().put("role", "QA").put("enabled", false), "admin");
        assertFalse(new PortalUsers(json, directory.toString()).loadUserByUsername("qa.user").isEnabled());
    }
}
