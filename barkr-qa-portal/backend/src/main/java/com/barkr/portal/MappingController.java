package com.barkr.portal;

import com.fasterxml.jackson.databind.node.ObjectNode;
import org.springframework.http.*;
import org.springframework.web.bind.annotation.*;
import org.springframework.web.multipart.MultipartFile;
import java.io.IOException;
import java.nio.charset.StandardCharsets;

@RestController
@RequestMapping("/api/configuration/mappings")
public class MappingController {
    private final MappingService mappings;
    public MappingController(MappingService mappings) { this.mappings = mappings; }

    @GetMapping("/{name}/download") public ResponseEntity<byte[]> download(@PathVariable String name) throws IOException {
        byte[] content = mappings.download(name);
        return ResponseEntity.ok().contentType(MediaType.APPLICATION_JSON)
                .header(HttpHeaders.CONTENT_DISPOSITION, ContentDisposition.attachment().filename(name, StandardCharsets.UTF_8).build().toString())
                .eTag(MappingService.hash(content)).body(content);
    }

    @PutMapping(value = "/{name}", consumes = MediaType.MULTIPART_FORM_DATA_VALUE)
    public ObjectNode replace(@PathVariable String name, @RequestParam String version, @RequestParam MultipartFile file) throws IOException {
        return mappings.replace(name, version, file);
    }
}
