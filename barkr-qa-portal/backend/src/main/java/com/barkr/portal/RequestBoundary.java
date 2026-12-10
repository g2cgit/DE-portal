package com.barkr.portal;

import jakarta.servlet.FilterChain;
import jakarta.servlet.ServletException;
import jakarta.servlet.http.HttpServletRequest;
import jakarta.servlet.http.HttpServletResponse;
import org.springframework.stereotype.Component;
import org.springframework.web.filter.OncePerRequestFilter;

import java.io.IOException;
import java.net.URI;
import java.util.Set;

@Component
public class RequestBoundary extends OncePerRequestFilter {
    @Override protected void doFilterInternal(HttpServletRequest request, HttpServletResponse response, FilterChain chain) throws ServletException, IOException {
        response.setHeader("X-Content-Type-Options", "nosniff");
        response.setHeader("X-Frame-Options", "DENY");
        if (request.getRequestURI().startsWith("/api/")) {
            response.setHeader("Cache-Control", "no-store");
            if (!Set.of("GET", "HEAD", "OPTIONS").contains(request.getMethod())) {
                String origin = request.getHeader("Origin");
                if (origin != null && !allowed(origin, request)) {
                    response.sendError(403, "Cross-origin execution requests are not allowed.");
                    return;
                }
            }
        }
        chain.doFilter(request, response);
    }

    static boolean allowed(String origin, HttpServletRequest request) {
        try {
            URI uri = URI.create(origin);
            int port = uri.getPort() < 0 ? ("https".equals(uri.getScheme()) ? 443 : 80) : uri.getPort();
            if (uri.getScheme() == null || uri.getHost() == null || !Set.of("http", "https").contains(uri.getScheme())) return false;
            return (uri.getScheme().equals(request.getScheme()) && uri.getHost().equals(request.getServerName()) && port == request.getServerPort())
                    || ("http".equals(uri.getScheme()) && Set.of("localhost", "127.0.0.1").contains(uri.getHost()) && port == 4200);
        } catch (IllegalArgumentException e) { return false; }
    }
}
