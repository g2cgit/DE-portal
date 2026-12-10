package com.barkr.portal;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import org.springframework.web.bind.annotation.*;
import java.io.IOException;

@RestController
@RequestMapping("/api/configuration")
public class DatabaseConfigurationController {
    private final DatabaseConfigurationService settings;
    public DatabaseConfigurationController(DatabaseConfigurationService settings) { this.settings = settings; }
    @GetMapping("/database") public ObjectNode read() throws IOException { return settings.read(); }
    @PutMapping("/database") public ObjectNode save(@RequestBody JsonNode request) throws IOException { return settings.save(request); }
    @PostMapping("/database/test") public ObjectNode test(@RequestBody JsonNode request) throws IOException { return settings.test(request); }
    @GetMapping("/cloud-sql") public ObjectNode catalog(@RequestParam(defaultValue = "") String project, @RequestParam(defaultValue = "") String instance) throws IOException {
        return settings.catalog(project, instance);
    }
}
