/** Types of tools/harness-files.mjs (REQ-501): the Atlas harness inputs a browser test needs. */
export interface HarnessFilesConfig {
  snapshotPath: string;
  detailsPath: string;
  harnessRoot?: string;
  pluginRoot?: string;
}

/** Absolute paths of the required harness inputs that are missing. */
export function missingHarnessFiles(config: HarnessFilesConfig): string[];

/** Throws an error listing the missing harness inputs and how to build them. */
export function checkHarnessFiles(config: HarnessFilesConfig): void;
