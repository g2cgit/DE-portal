package com.barkr.portal;

import org.springframework.stereotype.Controller;
import org.springframework.web.bind.annotation.GetMapping;

@Controller
public class SpaController {
    @GetMapping({"/login", "/run", "/history", "/qa-review", "/reports", "/configuration", "/runs/{id}"})
    public String page() { return "forward:/index.html"; }
}
