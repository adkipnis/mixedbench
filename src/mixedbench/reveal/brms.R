# brms.R fits every reveal fit of one batch by brms through cmdstanr, in one R session.
#
# Usage: Rscript brms.R <dir> <compiled>
# <dir> holds what Python hands over:
#   table.csv    the batch's aliased table (`revealed`): y, x1, ..., g1, ..., row, held, test, ranks
#   input.json   the formula, family, link, prior per class, the fits as (level, replication)
#                pairs, the sampler's settings and the seed
# <compiled> holds brms's Stan program and its executable. A fit's data change, not its program,
# so the program compiles once per problem and every later fit, in this session or a later
# batch's, reuses the executable.
# Each fit sees the rows outside the batch and the held rows ranked below its level.
# brms.R writes back into <dir>:
#   fits.csv         per fit: seconds, rows seen, the posterior means of sigma and of the first
#                    factor's intercept variance, the largest R-hat and smallest bulk and tail ESS
#                    over the global parameters, divergences
#   predictions.csv  per fit and predicted row: the linear predictor's posterior mean and sd and
#                    the mean's posterior mean, with the random effects (a group the fit did not
#                    see is drawn from the population); level 0 predicts every held row, the
#                    others the test rows
#   groups.csv       per fit and held group of the first factor: its rows seen, its intercept's
#                    posterior mean and sd; a group the fit did not see has mean 0 and sd the
#                    root of the intercept variance's posterior mean

suppressPackageStartupMessages({
  library(brms)
  library(cmdstanr)
  library(posterior)
})

seenRows <- function(table, level, replication) {
  rank <- table[[paste0("rank_", replication)]]
  !table$held | (rank >= 0 & rank < level)
}

fitOne <- function(rows, input, seed) {
  settings <- input$settings
  brm(
    as.formula(input$formula), data = rows,
    family = brmsfamily(input$family, link = input$link),
    prior = set_prior(unlist(input$prior), class = names(input$prior)),
    backend = "cmdstanr", chains = settings$chains, cores = settings$cores,
    warmup = settings$warmup, iter = settings$warmup + settings$draws,
    control = list(adapt_delta = settings$adapt_delta, max_treedepth = settings$max_treedepth,
                   metric = settings$metric),
    seed = seed, refresh = 0, silent = 2
  )
}

describeOne <- function(model, table, rows, level, replication, g) {
  predicted <- if (level == 0) table[table$held, ] else table[table$held & table$test, ]
  eta <- posterior_linpred(model, newdata = predicted, allow_new_levels = TRUE,
                           sample_new_levels = "gaussian")
  mu <- posterior_epred(model, newdata = predicted, allow_new_levels = TRUE,
                        sample_new_levels = "gaussian")
  predictions <- data.frame(level = level, replication = replication, row = predicted$row,
                            eta = colMeans(eta), eta_sd = apply(eta, 2, sd), mu = colMeans(mu))
  draws <- as_draws_df(model)
  sd_name <- sprintf("sd_%s__Intercept", g)
  tau2 <- mean(draws[[sd_name]]^2)
  held <- sort(unique(as.character(table[[g]][table$held])))
  seen <- table(factor(as.character(rows[[g]]), levels = held))
  names <- sprintf("r_%s[%s,Intercept]", g, held)
  present <- names %in% variables(draws)
  effect <- rep(0, length(held)); effect_sd <- rep(sqrt(tau2), length(held))
  for (i in which(present)) {
    effect[i] <- mean(draws[[names[i]]]); effect_sd[i] <- sd(draws[[names[i]]])
  }
  groups <- data.frame(level = level, replication = replication, group = held,
                       n_seen = as.integer(seen[held]), effect = effect, effect_sd = effect_sd)
  globals <- grep("^(b_|sd_|cor_)|^sigma$", variables(draws), value = TRUE)
  summary <- summarise_draws(subset_draws(draws, variable = globals), "rhat", "ess_bulk",
                             "ess_tail")
  sampler <- nuts_params(model)
  divergences <- sum(sampler$Value[sampler$Parameter == "divergent__"])
  fit <- data.frame(
    sigma = if ("sigma" %in% variables(draws)) mean(draws$sigma) else NA, tau2 = tau2,
    rhat = max(summary$rhat), ess_bulk = min(summary$ess_bulk),
    ess_tail = min(summary$ess_tail), divergences = divergences
  )
  list(predictions = predictions, groups = groups, fit = fit)
}

print(sessionInfo())
args <- commandArgs(trailingOnly = TRUE)
dir <- args[[1]]
options(cmdstanr_write_stan_file_dir = args[[2]])
input <- jsonlite::read_json(file.path(dir, "input.json"))
table <- read.csv(file.path(dir, "table.csv"), check.names = FALSE)
factors <- unlist(input$factors)
for (g in factors) table[[g]] <- as.character(table[[g]])
g <- factors[[1]]
table$held <- as.logical(table$held)
table$test <- as.logical(table$test)
fits <- list(); predictions <- list(); groups <- list()
for (k in seq_along(input$fits)) {
  pair <- input$fits[[k]]
  level <- pair[[1]]; replication <- pair[[2]]
  rows <- table[seenRows(table, level, replication) & !table$test, ]
  start <- Sys.time()
  described <- tryCatch(
    describeOne(fitOne(rows, input, input$seed + k), table, rows, level, replication, g),
    error = function(e) structure(conditionMessage(e), class = "failed")
  )
  seconds <- as.numeric(Sys.time() - start, units = "secs")
  if (inherits(described, "failed")) {
    fit <- data.frame(status = "error", message = gsub("\\s*\n\\s*", " ", unclass(described)),
                      sigma = NA, tau2 = NA, rhat = NA, ess_bulk = NA, ess_tail = NA,
                      divergences = NA)
  } else {
    fit <- data.frame(status = "ok", message = "", described$fit)
    predictions[[length(predictions) + 1]] <- described$predictions
    groups[[length(groups) + 1]] <- described$groups
  }
  fits[[k]] <- data.frame(level = level, replication = replication, seconds = seconds,
                          n_seen = nrow(rows), fit)
  cat(sprintf("fit level %d replication %d: %s in %.1fs\n", level, replication, fit$status,
              seconds))
  # each fit's rows as it ends, so a job stopped mid-batch keeps the fits it finished
  write.csv(do.call(rbind, fits), file.path(dir, "fits.csv"), row.names = FALSE)
  if (length(predictions) > 0) {
    write.csv(do.call(rbind, predictions), file.path(dir, "predictions.csv"), row.names = FALSE)
    write.csv(do.call(rbind, groups), file.path(dir, "groups.csv"), row.names = FALSE)
  }
}
cat(as.character(packageVersion("brms")), as.character(packageVersion("cmdstanr")),
    as.character(packageVersion("posterior")), cmdstanr::cmdstan_version(), "\n",
    file = file.path(dir, "stack.version"))
