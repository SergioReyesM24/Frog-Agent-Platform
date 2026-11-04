// @vitest-environment jsdom
import {cleanup,render,screen,fireEvent} from "@testing-library/react";
import {afterEach,expect,it,vi} from "vitest";
import {EvaluationEvidence} from "./EvaluationEvidence";
afterEach(()=>{cleanup();vi.unstubAllGlobals();});
const capture={id:"a".repeat(64),criterion_id:"AC01",label:"Error visible",width:1440,height:900,sha256:"b".repeat(64),expires_at:"2026-11-11T12:00:00+00:00",expired:false};
it("links a criterion screenshot to authenticated viewing and download",async()=>{
  vi.stubGlobal("fetch",vi.fn(async()=>({ok:true,json:async()=>[capture]})));
  render(<EvaluationEvidence evaluationId="evaluation" status="COMPLETED"/>);
  await screen.findByRole("img",{name:"AC01: Error visible"});
  expect(screen.getByRole("link",{name:"Descargar captura PNG"}).getAttribute("href")).toBe(`/api/change-evaluations/evaluation/screenshots/${capture.id}?download=true`);
  expect(screen.getByRole("link",{name:"Ampliar AC01: Error visible"}).getAttribute("target")).toBe("_blank");
});
it("keeps expired evidence metadata without fetching the image",async()=>{
  vi.stubGlobal("fetch",vi.fn(async()=>({ok:true,json:async()=>[{...capture,expired:true}]})));
  render(<EvaluationEvidence evaluationId="evaluation" status="STALE"/>);
  await screen.findByText("Captura caducada");
  expect(screen.queryByRole("img")).toBeNull();
  expect(screen.queryByRole("link",{name:"Descargar captura PNG"})).toBeNull();
});
it("explains authentication and unavailable images without losing the report",async()=>{
  vi.stubGlobal("fetch",vi.fn(async()=>({ok:false,status:401})));
  const view=render(<EvaluationEvidence evaluationId="evaluation" status="COMPLETED"/>);
  await screen.findByText("Inicia sesión como administrador para ver las capturas.");
  view.unmount();
  vi.stubGlobal("fetch",vi.fn(async()=>({ok:true,json:async()=>[capture]})));
  render(<EvaluationEvidence evaluationId="evaluation" status="COMPLETED"/>);
  fireEvent.error(await screen.findByRole("img"));
  await screen.findByText(/Una captura no está disponible/);
});
