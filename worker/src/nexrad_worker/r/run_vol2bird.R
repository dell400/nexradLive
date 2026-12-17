# Usage: Rscript run_vol2bird.R <scan file> <output vp csv>
# Runs vol2bird with MistNet rain filtering on one NEXRAD Level II volume scan.
args <- commandArgs(trailingOnly = TRUE)
if (length(args) != 2) stop("usage: run_vol2bird.R <scan> <out.csv>")
scan <- args[[1]]
out <- args[[2]]

suppressMessages(library(vol2birdR))

model <- file.path(Sys.getenv("MISTNET_HOME"), "data", "mistnet_nexrad.pt")
if (!file.exists(model)) stop(paste("MistNet model not found:", model))

cfg <- vol2bird_config()
cfg$useMistNet <- TRUE
cfg$mistNetPath <- model

invisible(capture.output(vol2bird(scan, cfg, vpfile = out, verbose = FALSE)))
if (!file.exists(out)) stop(paste("vol2bird wrote no profile for", scan))
