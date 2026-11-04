// @vitest-environment jsdom
import {cleanup, fireEvent, render, screen, waitFor} from "@testing-library/react";
import {afterEach, expect, it, vi} from "vitest";
import {RepositoryEvaluationSettings} from "./RepositoryEvaluationSettings";

afterEach(()=>{cleanup();vi.unstubAllGlobals();});
const settings = {revision:7,agents:["investigator"],settings:{automation:{trigger:"manual"},environments:{preview:{agent:"investigator",timeout_minutes:10,ci:{token_env:"FROG_DEPLOYMENT_PREVIEW_TOKEN",url_templates:["https://pr-{pull_request}.example.test"],max_age_seconds:900}}}},credential_configured:{preview:true}};

it("saves a scoped CI policy with revision protection and preserves the stored credential",async()=>{
  const requests:RequestInit[]=[];
  vi.stubGlobal("fetch",vi.fn(async (_path:string,init?:RequestInit)=>{
    if(init?.method === "PUT") requests.push(init);
    return {ok:true,json:async()=>init?.method === "PUT" ? {saved:true} : settings};
  }));
  render(<RepositoryEvaluationSettings repository="app"/>);
  fireEvent.click(screen.getByRole("button",{name:"Configurar evaluación"}));
  await screen.findByLabelText("Cuándo evaluar");
  fireEvent.change(screen.getByLabelText("Cuándo evaluar"),{target:{value:"pull_request"}});
  fireEvent.click(screen.getByRole("button",{name:"Guardar configuración de evaluación"}));
  await screen.findByRole("button",{name:"Aplicar configuración de evaluación"});
  expect(requests).toHaveLength(1);
  expect(requests[0].headers).toMatchObject({"If-Match":"7"});
  const body=JSON.parse(String(requests[0].body));
  expect(body).toMatchObject({repository:"app",environment:"preview",automation:{trigger:"pull_request",environment:"preview"},target:{agent:"investigator",timeout_minutes:10}});
  expect(body.credential).toBeUndefined();
});

it("requires a fresh credential when changing its reference or creating another environment",async()=>{
  vi.stubGlobal("fetch",vi.fn(async()=>({ok:true,json:async()=>settings})));
  render(<RepositoryEvaluationSettings repository="app"/>);
  fireEvent.click(screen.getByRole("button",{name:"Configurar evaluación"}));
  const token=await screen.findByLabelText("Credencial del CI") as HTMLInputElement;
  expect(token.required).toBe(false);
  fireEvent.change(screen.getByLabelText("Referencia de credencial del CI"),{target:{value:"FROG_DEPLOYMENT_NEW_TOKEN"}});
  expect(token.required).toBe(true);
  fireEvent.change(screen.getByLabelText("Entorno de evaluación"),{target:{value:"another"}});
  await waitFor(()=>expect((screen.getByLabelText("Cómo localizar el despliegue") as HTMLSelectElement).value).toBe("fixed"));
  expect((screen.getByLabelText("URL de la aplicación") as HTMLInputElement).value).toBe("");
});

it("explains authentication failures in the repository form",async()=>{
  vi.stubGlobal("fetch",vi.fn(async()=>({ok:false,status:401,json:async()=>({detail:"Unauthorized"})})));
  render(<RepositoryEvaluationSettings repository="app"/>);
  fireEvent.click(screen.getByRole("button",{name:"Configurar evaluación"}));
  await screen.findByText("Inicia sesión como administrador para configurar la evaluación.");
});
