package com.barkr.portal;

import org.springframework.security.core.Authentication;
import org.springframework.stereotype.Component;
import java.util.Set;

@Component("pipelineAccess")
public class PipelineAccess {
    public boolean mayRun(String mode, Authentication auth) {
        if (auth == null || !auth.isAuthenticated() || auth.getAuthorities().stream().noneMatch(role -> Set.of("ROLE_QA", "ROLE_ADMIN").contains(role.getAuthority()))) return false;
        return Set.of("input", "database").contains(mode) || auth.getAuthorities().stream().anyMatch(role -> role.getAuthority().equals("ROLE_ADMIN"));
    }
}
