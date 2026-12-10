package com.barkr.portal;

import jakarta.servlet.MultipartConfigElement;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.boot.web.servlet.MultipartConfigFactory;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.util.unit.DataSize;

@Configuration
public class UploadConfiguration {
    @Bean
    public MultipartConfigElement multipartConfigElement(@Value("${portal.max-upload-mb:1024}") long maxUploadMb) {
        if (maxUploadMb <= 0) throw new IllegalArgumentException("Upload limit must be positive.");
        MultipartConfigFactory factory = new MultipartConfigFactory();
        factory.setMaxFileSize(DataSize.ofMegabytes(maxUploadMb));
        // Leave room for multipart headers and the other form fields at the file boundary.
        factory.setMaxRequestSize(DataSize.ofMegabytes(maxUploadMb + 1));
        factory.setFileSizeThreshold(DataSize.ofBytes(0));
        return factory.createMultipartConfig();
    }
}
