export function readConfig(env?:NodeJS.ProcessEnv):{
  hostNodeModules:string;hostFrontend:string;harnessPort:number;pluginPort:number;webPort:number;
  hostOrigin:string;harnessOrigin:string;pluginOrigin:string;webOrigin:string;
  snapshotPath:string;detailsPath:string;
};
