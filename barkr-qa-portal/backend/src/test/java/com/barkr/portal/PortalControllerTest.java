package com.barkr.portal;

import com.fasterxml.jackson.databind.ObjectMapper;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;
import org.springframework.mock.web.MockMultipartFile;
import org.springframework.test.web.servlet.setup.MockMvcBuilders;
import org.springframework.web.multipart.MultipartFile;
import java.nio.file.*;
import java.nio.charset.StandardCharsets;

import static org.mockito.ArgumentMatchers.*;
import static org.mockito.Mockito.*;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.multipart;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.*;

class PortalControllerTest {
    @TempDir Path temporary;

    @ParameterizedTest @ValueSource(strings = {"load", "check", "input"})
    void individualListingRequestForwardsThePreviewAndExactRows(String mode) throws Exception {
        QaService service = mock(QaService.class);
        when(service.create(mode, "card", null, null, null, false, "preview", "[2,40]"))
                .thenReturn(new ObjectMapper().createObjectNode().put("id", "SELECTED"));
        var mvc = MockMvcBuilders.standaloneSetup(new PortalController(service)).build();
        mvc.perform(multipart("/api/runs").param("mode", mode).param("asset", "card")
                        .param("previewId", "preview").param("selectedRows", "[2,40]"))
                .andExpect(status().isAccepted()).andExpect(jsonPath("$.id").value("SELECTED"));
        verify(service).create(mode, "card", null, null, null, false, "preview", "[2,40]");
        verifyNoMoreInteractions(service);
    }

    @Test void detailedReportJsonDownloadReturnsTheOriginalBytesAndJsonFilename() throws Exception {
        QaService service = mock(QaService.class);
        Path original = temporary.resolve("original.json");
        byte[] bytes = "[\n {\"problematic_key\":\"edition\",\"issue\":\"Check\",\"affected_ids\":[\"one\",\"two\"]}\n]\n".getBytes(StandardCharsets.UTF_8);
        Files.write(original, bytes);
        when(service.jsonReportPath("detail")).thenReturn(original);
        when(service.reportName("detail")).thenReturn("RUN-TEST_detailed_report.csv");
        var mvc = MockMvcBuilders.standaloneSetup(new PortalController(service)).build();
        mvc.perform(get("/api/reports/detail/download").param("format", "json"))
                .andExpect(status().isOk()).andExpect(content().contentTypeCompatibleWith("application/json"))
                .andExpect(header().string("Content-Disposition", org.hamcrest.Matchers.containsString("RUN-TEST_detailed_report.json")))
                .andExpect(content().bytes(bytes));
        org.junit.jupiter.api.Assertions.assertArrayEquals(bytes, Files.readAllBytes(original));
        verify(service).jsonReportPath("detail"); verify(service).reportName("detail"); verifyNoMoreInteractions(service);
    }

    @Test void defaultDownloadIsTheOnlyCsvRepresentation() throws Exception {
        QaService service = mock(QaService.class);
        Path csv = temporary.resolve("detailed.csv");
        String text = "problematic_key,issue,affected_ids\ncreation_year_start,Out of order,one\n,,two\n";
        Files.writeString(csv, text);
        when(service.reportPath("detail")).thenReturn(csv);
        when(service.reportName("detail")).thenReturn("RUN-TEST_detailed_report.csv");
        var mvc = MockMvcBuilders.standaloneSetup(new PortalController(service)).build();
        mvc.perform(get("/api/reports/detail/download"))
                .andExpect(status().isOk()).andExpect(content().contentTypeCompatibleWith("text/csv"))
                .andExpect(content().string(text));
        mvc.perform(get("/api/reports/detail/download").param("format", "grouped")).andExpect(status().isBadRequest());
        verify(service).reportPath("detail"); verify(service).reportName("detail"); verifyNoMoreInteractions(service);
    }

    @Test void nativeReportPaginationOnlyReadsTheExistingReport() throws Exception {
        QaService service = mock(QaService.class);
        when(service.preview("native-report", 1)).thenReturn(new ObjectMapper().createObjectNode().put("kind", "native_qa_report").put("page", 1));
        var mvc = MockMvcBuilders.standaloneSetup(new PortalController(service)).build();
        mvc.perform(get("/api/reports/native-report/preview").param("page", "1"))
                .andExpect(status().isOk()).andExpect(jsonPath("$.kind").value("native_qa_report")).andExpect(jsonPath("$.page").value(1));
        verify(service).preview("native-report", 1);
        verifyNoMoreInteractions(service);
    }

    @Test void expandingAffectedIdsReadsTheRequestedOriginalRowAndPage() throws Exception {
        QaService service = mock(QaService.class);
        var response = new ObjectMapper().createObjectNode().put("row", 25).put("page", 2).put("total", 251);
        response.putArray("affected_ids").add("last-id");
        when(service.affectedIds("native-report", 25, 2)).thenReturn(response);
        var mvc = MockMvcBuilders.standaloneSetup(new PortalController(service)).build();
        mvc.perform(get("/api/reports/native-report/affected-ids").param("row", "25").param("page", "2"))
                .andExpect(status().isOk()).andExpect(jsonPath("$.affected_ids[0]").value("last-id")).andExpect(jsonPath("$.total").value(251));
        verify(service).affectedIds("native-report", 25, 2);
        verifyNoMoreInteractions(service);
    }

    @ParameterizedTest
    @ValueSource(strings = {"load", "input", "check"})
    void uploadedJsonPreservesTheRequestedPipelineMode(String requestedMode) throws Exception {
        QaService service = mock(QaService.class);
        when(service.create(eq(requestedMode), eq("watch"), isNull(), any(MultipartFile.class), eq(25), eq(false)))
                .thenReturn(new ObjectMapper().createObjectNode().put("id", "PIPELINE").put("mode", requestedMode));
        var mvc = MockMvcBuilders.standaloneSetup(new PortalController(service)).build();
        var upload = new MockMultipartFile("file", "watch.json", "application/json", "[{\"asset_type\":\"Watch\"}]".getBytes());
        mvc.perform(multipart("/api/runs").file(upload).param("mode", requestedMode).param("asset", "watch").param("limit", "25"))
                .andExpect(status().isAccepted()).andExpect(jsonPath("$.mode").value(requestedMode));
        verify(service).create(eq(requestedMode), eq("watch"), isNull(), any(MultipartFile.class), eq(25), eq(false));
        verifyNoMoreInteractions(service);
    }

    @Test void databaseDiscoveryDoesNotReceiveAnUploadedFile() throws Exception {
        QaService service = mock(QaService.class);
        when(service.create("database", "all", null, null, null, true))
                .thenReturn(new ObjectMapper().createObjectNode().put("id", "DISCOVERY").put("mode", "database"));
        var mvc = MockMvcBuilders.standaloneSetup(new PortalController(service)).build();
        mvc.perform(multipart("/api/runs").param("mode", "database").param("balanced", "true"))
                .andExpect(status().isAccepted()).andExpect(jsonPath("$.mode").value("database"));
        verify(service).create("database", "all", null, null, null, true);
        verifyNoMoreInteractions(service);
    }
}
