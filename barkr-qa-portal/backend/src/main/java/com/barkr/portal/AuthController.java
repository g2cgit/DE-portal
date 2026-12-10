package com.barkr.portal;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;
import org.springframework.security.core.Authentication;
import org.springframework.security.web.csrf.CsrfToken;
import org.springframework.web.bind.annotation.*;
import java.io.IOException;

@RestController
@RequestMapping("/api/auth")
public class AuthController {
    private final PortalUsers users;
    private final ObjectMapper json;
    public AuthController(PortalUsers users, ObjectMapper json) { this.users = users; this.json = json; }
    @GetMapping("/session") public ObjectNode session(Authentication auth, CsrfToken csrf) {
        ObjectNode result = json.createObjectNode().put("setupRequired", users.setupRequired()).put("csrfToken", csrf.getToken());
        result.set("user", auth == null ? json.nullNode() : users.publicUser(auth.getName())); return result;
    }
    @PostMapping("/setup") public ObjectNode setup(@RequestBody JsonNode body) throws IOException { return users.setup(body); }
    @GetMapping("/users") public JsonNode list() { return users.list(); }
    @PostMapping("/users") public JsonNode create(@RequestBody JsonNode body, Authentication auth) throws IOException { return users.create(body, auth.getName()); }
    @PutMapping("/users/{username}") public JsonNode update(@PathVariable String username, @RequestBody JsonNode body, Authentication auth) throws IOException { return users.update(username, body, auth.getName()); }
}
